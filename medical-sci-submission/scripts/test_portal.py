"""Synthetic fixtures only. No browser, account, or registry discovery."""
import json
import io
from contextlib import redirect_stdout, redirect_stderr
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from author_model import DEFAULT_PAPER, ROLES


def fixture(root, count=8):
    src = root / "finished"
    src.mkdir()
    people = [dict(author_id=str(i), first_name="Test", last_name=f"Person{i}",
                   email=f"person{i}@example.test", default_affiliation_ids=["u"])
              for i in range(count)]
    registry = dict(schema_version=1, authors=people, grants=[], affiliations=[
        dict(affiliation_id="u", name_en="Example Institute", city="Testville",
             country="Testland", ringgold_match="Example Institute (Testville)")])
    paper = dict(DEFAULT_PAPER, manuscript_title="Synthetic title", authors=[
        dict(author_id=str(i), corresponding=i < 2, co_first=False,
             contribution_roles_override=ROLES[-2:]) for i in range(count)])
    config = dict(journal="Example Journal", journal_id="EXAMPLE", draft_id="d1",
                  article_type="Article", primary_id="0", abstract="Synthetic abstract",
                  keywords=["alpha", "beta", "gamma"], funding="Example award",
                  classifications=["A", "B", "C"], classification_min=3, classification_max=5,
                  data_statement="x" * 200, field="Example field", data_answer="No",
                  data_reason="Other", confirmed=True,
                  files={"Manuscript": ["text.docx"],
                         "Declaration of competing interests": ["statement.pdf"]})
    for names in config["files"].values():
        (src / names[0]).write_text(names[0], encoding="utf8")
    for key, obj in [("paper_authors", paper), ("registry", registry), ("config", config)]:
        (root / (key + ".json")).write_text(json.dumps(obj), encoding="utf8")
    return config


class Portal(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.config = fixture(self.root)
        self.out = self.root / "v1"

    def build(self):
        import portal_bundle as bundle
        cfg = self.root / "config.json"
        cfg.write_text(json.dumps(self.config), encoding="utf8")
        return bundle.build(self.root / "finished", self.root / "paper_authors.json",
                            cfg, self.out, self.root / "registry.json")

    def test_boundary_and_contacts(self):
        payload = self.build()
        self.assertEqual(len(payload["data_statement"]), 200)
        self.assertEqual(sum(a["corresponding"] for a in payload["authors"]), 2)
        self.assertEqual(payload["keywords"], "alpha; beta; gamma")
        self.assertEqual(sorted(p.name for p in (self.out / "Upload_Ready").iterdir()),
                         ["04_Manuscript.docx", "05_Declaration_of_Interest.pdf"])
        with self.assertRaises(ValueError):
            self.build()

    def test_over_limit(self):
        self.config["data_statement"] += "x"
        with self.assertRaisesRegex(ValueError, "200"):
            self.build()
        self.assertFalse(self.out.exists())

    def test_resolved_paper_before_draft(self):
        import elsevier_nse_assist as cli
        from author_model import resolve
        from portal_bundle import build, read
        self.config.pop("draft_id")
        cfg = self.root / "config.json"
        cfg.write_text(json.dumps(self.config))
        model = resolve(read(self.root / "registry.json"), read(self.root / "paper_authors.json"))
        path = self.root / "paper_authors_resolved.json"
        path.write_text(json.dumps(model))
        data = build(self.root / "finished", path, cfg, self.out)
        self.assertEqual([a["author_id"] for a in data["authors"]], list("01234567"))
        args = ["--payload", str(self.out / "portal_payload.json"), "--page", "fixture",
                "--step", "1", "--authorized"]
        with patch.object(subprocess, "run") as run, redirect_stderr(io.StringIO()):
            with self.assertRaises(SystemExit):
                cli.main(args)
            run.assert_not_called()
        browser = FakeOrca(dict(data, draft_id="d1"), 1)
        with patch.object(subprocess, "run", browser.call):
            self.assertEqual(cli.main(args + ["--draft-id", "d1"]), 0)
        self.assertEqual(browser.actions, ["article-type", "continue"])

    def test_invalid_step_controls(self):
        data = self.build()
        for control in (dict(id='bad"] button', kind="click"), dict(id="article-type", kind="fill")):
            browser = FakeOrca(data, 1)
            browser.override = {"controls": {"article-type": control}}
            with self.assertRaises(SystemExit), redirect_stderr(io.StringIO()):
                browser.run(self.out, 1, 1)
            self.assertFalse(browser.actions)

    def test_upload_timeout(self):
        import elsevier_nse_assist as cli
        browser = FakeOrca(self.build(), 2)
        browser.fields["files"].append(dict(slot="Manuscript", name="04_Manuscript.docx", delete=False))
        with patch.object(cli.time, "monotonic", side_effect=[0, 91]), redirect_stderr(io.StringIO()):
            with self.assertRaises(SystemExit):
                browser.run(self.out, 2, 2)
        self.assertFalse(browser.actions)

    def test_partial_save_requires_progress(self):
        browser = FakeOrca(self.build(), 5)
        browser.stuck = True
        with self.assertRaises(SystemExit), redirect_stderr(io.StringIO()):
            browser.run(self.out, 5, 5)
        self.assertEqual(browser.actions, ["funding", "continue"])

    def test_other_draft_cannot_override(self):
        import elsevier_nse_assist as cli
        self.build()
        with patch.object(subprocess, "run") as run, redirect_stderr(io.StringIO()):
            with self.assertRaises(SystemExit):
                cli.main(["--payload", str(self.out / "portal_payload.json"), "--step", "2",
                          "--page", "fixture", "--draft-id", "d2", "--authorized"])
            run.assert_not_called()

    def test_three_authors_and_different_primary(self):
        paper = self.root / "paper_authors.json"
        record = json.loads(paper.read_bytes())
        record["authors"] = record["authors"][:3]
        paper.write_text(json.dumps(record))
        data = self.build()
        browser = FakeOrca(data, 4)
        browser.fields["primary"] = data["authors"][1]["email"]
        with self.assertRaises(SystemExit), redirect_stderr(io.StringIO()):
            browser.run(self.out, 4, 4)
        self.assertFalse(browser.actions)
        browser.fields["primary"] = ""
        browser.run(self.out, 4, 4)
        self.assertEqual(browser.actions.count("add-author"), 3)
        self.assertEqual(browser.actions.count("roles"), 6)

    def test_full_extraction_and_manual_mismatch(self):
        data = self.build()
        browser = FakeOrca(data, 3)
        browser.fields["keywords"] = data["keywords"]
        browser.run(self.out, 3, 3)
        self.assertEqual(browser.actions, ["continue"])
        browser = FakeOrca(data, 3)
        browser.fields.update(title="Short title", abstract="Short abstract")
        browser.run(self.out, 3, 3)
        self.assertEqual(browser.actions, ["title", "abstract", "keywords", "continue"])

    def test_all_slots_and_originals(self):
        from portal_bundle import SLOTS, OPTIONAL
        src = self.root / "finished"
        for slot in OPTIONAL:
            name = SLOTS[slot] + "-original.PDF"
            (src / name).write_bytes(name.encode())
            self.config["files"][slot] = [name]
        before = {p: p.read_bytes() for p in src.iterdir()}
        data = self.build()
        self.assertEqual(before, {p: p.read_bytes() for p in src.iterdir()})
        for slot, prefix in SLOTS.items():
            name = self.config["files"][slot][0]
            target = self.out / "Upload_Ready" / (prefix + Path(name).suffix)
            self.assertEqual(target.read_bytes(), before[src / name])
        browser = FakeOrca(data, 2)
        browser.run(self.out, 2, 2)
        self.assertEqual(browser.actions.count("file"), 9)

    def test_private_alias(self):
        (self.root / "finished" / "alias.pdf").hardlink_to(self.root / "registry.json")
        self.config["files"]["Manuscript"] = ["alias.pdf"]
        with self.assertRaises(ValueError):
            self.build()
        self.assertFalse(self.out.exists())

    def test_offline(self):
        import elsevier_nse_assist as cli
        self.build()
        path = self.out / "portal_payload.json"
        before = {p: p.read_bytes() for p in self.out.rglob("*") if p.is_file()}
        with patch.object(subprocess, "run") as run:
            self.assertEqual(cli.main(["--payload", str(path), "--dry-run"]), 0)
            run.assert_not_called()
        self.assertEqual(before, {p: p.read_bytes() for p in self.out.rglob("*") if p.is_file()})

    def test_resume(self):
        data = self.build()
        browser = FakeOrca(data, 2)
        browser.fields["files"].append(dict(slot="Manuscript", name="04_Manuscript.docx", delete=True))
        browser.run(self.out, 2, 3)
        self.assertEqual(browser.actions.count("file"), 1)
        self.assertEqual(browser.actions.count("keywords"), 1)
        self.assertNotIn("title", browser.actions)
        self.assertNotIn("abstract", browser.actions)

    def test_authorization_and_range(self):
        import elsevier_nse_assist as cli
        self.build()
        base = ["--payload", str(self.out / "portal_payload.json"), "--page", "fixture"]
        with patch.object(subprocess, "run") as run, redirect_stderr(io.StringIO()):
            for flags in ([], ["--authorized", "--step", "8"],
                          ["--authorized", "--step", "1", "--to-step", "3"],
                          ["--authorized", "--from-step", "5", "--to-step", "4"]):
                with self.assertRaises(SystemExit):
                    cli.main(base + flags)
            run.assert_not_called()

    def test_blockers_and_wrong_draft(self):
        data = self.build()
        for changes in ({"login": True}, {"registration": True}, {"verification": True},
                        {"terms": True}, {"pending": True}, {"ambiguous": True},
                        {"logged_in": False}, {"journal": "Other"}, {"draft_id": "d2"},
                        {"journal_id": "OTHER"}, {"step": 3}, {"page_id": "review"},
                        {"url": "https://submit.editorialmanager.com.evil.test/EXAMPLE/d1"},
                        {"url": "https://submit.editorialmanager.com/EXAMPLE/d2"},
                        {"url": "https://submit.editorialmanager.com/EXAMPLE/d1/review"}):
            with self.subTest(changes=changes), redirect_stderr(io.StringIO()):
                browser = FakeOrca(data, 1)
                browser.override = changes
                with self.assertRaises(SystemExit):
                    browser.run(self.out, 1, 1)
                self.assertFalse(browser.actions)

    def test_review_redirect_before_write(self):
        browser = FakeOrca(self.build(), 1)
        browser.redirect_at = 3
        with self.assertRaises(SystemExit), redirect_stderr(io.StringIO()):
            browser.run(self.out, 1, 1)
        self.assertEqual(browser.reads, 3)
        self.assertFalse(browser.actions)

    def test_review_receipt_only(self):
        data = self.build()
        for done in (list(range(1, 8)), [1, 2, 3, 4, 5, 6, 6], list(range(1, 7))):
            browser = FakeOrca(data, 7)
            browser.step, browser.page_id, browser.done = 8, "review", done
            with redirect_stdout(io.StringIO()) as output, redirect_stderr(io.StringIO()):
                if 7 in done:
                    browser.run(self.out, 7, 7)
                    self.assertEqual(json.loads(output.getvalue()),
                                     {"draft_url": browser.url, "done": done, "submitted": False})
                else:
                    with self.assertRaises(SystemExit):
                        browser.run(self.out, 7, 7)
                    self.assertFalse(output.getvalue())
            self.assertFalse(browser.actions)

    def test_extraction(self):
        browser = FakeOrca(self.build(), 2)
        browser.page_id = "extraction-in-progress"
        browser.delay = 2
        browser.run(self.out, 2, 2)
        self.assertEqual(browser.actions, [])

    def test_full_range(self):
        browser = FakeOrca(self.build(), 1)
        browser.run(self.out, 1, 7)
        self.assertEqual(browser.actions.count("roles"), 16)
        self.assertEqual(browser.actions.count("add-author"), 8)
        self.assertEqual(browser.fields["primary"], "person0@example.test")
        self.assertEqual(browser.step, 8)
        self.assertEqual(browser.fields["field"], self.config["field"])

    def test_resume_authors(self):
        data = self.build()
        browser = FakeOrca(data, 4)
        browser.fields["authors"] = data["authors"][:7]
        browser.run(self.out, 4, 4)
        self.assertEqual(browser.actions.count("roles"), 2)
        self.assertEqual(browser.actions.count("add-author"), 1)

    def test_wrong_author(self):
        data = self.build()
        browser = FakeOrca(data, 4)
        browser.fields["authors"] = [data["authors"][1]]
        with self.assertRaises(SystemExit):
            browser.run(self.out, 4, 4)
        self.assertFalse(browser.actions)

    def test_ambiguous(self):
        browser = FakeOrca(self.build(), 4)
        browser.duplicate = True
        with self.assertRaises(SystemExit):
            browser.run(self.out, 4, 4)
        self.assertNotIn("save-author", browser.actions)

    def test_no_new_draft(self):
        browser = FakeOrca(self.build(), 1)
        browser.done.append(1)
        browser.run(self.out, 1, 1)
        self.assertFalse(browser.actions)

    def test_inline_registry_and_slots(self):
        self.config["registry"] = json.loads((self.root / "registry.json").read_text())
        self.config["registry"]["affiliations"][0].pop("ringgold_match")
        self.config["files"]["Figure"] = ["a.TIFF", "b.TIFF"]
        for name in self.config["files"]["Figure"]:
            (self.root / "finished" / name).write_text(name)
        from portal_bundle import build
        cfg = self.root / "config.json"
        cfg.write_text(json.dumps(self.config))
        with patch.dict("os.environ", {"MEDPAPER_AUTHOR_REGISTRY": "DO-NOT-READ"}):
            data = build(self.root / "finished", self.root / "paper_authors.json", cfg, self.out)
        self.assertTrue((self.out / "Upload_Ready" / "07_Figure_02.TIFF").is_file())
        FakeOrca(data, 4).run(self.out, 4, 4)

    def test_pending_or_missing(self):
        for key, value in (("confirmed", False), ("funding", "pending"), ("primary_id", "7"),
                           ("funding", "Draft pending author confirmation"), ("field", "待确认"),
                           ("keywords", ["one", "TBD"]),
                           ("classifications", ["A"]), ("files", {"Manuscript": ["text.docx"]})):
            with self.subTest(key=key), patch.dict(self.config, {key: value}):
                with self.assertRaises(ValueError):
                    self.build()
                self.assertFalse(self.out.exists())

    def test_changed_file(self):
        from portal_bundle import validate
        data = self.build()
        (self.out / "Upload_Ready" / "04_Manuscript.docx").write_bytes(b"changed")
        with self.assertRaises(ValueError):
            validate(data, self.out)


class FakeOrca:
    """Replace the browser transport only, including during receipt verification."""
    def __init__(self, data, step):
        import elsevier_nse_assist as cli
        self.data, self.step, self.page_id = data, step, cli.PAGES[step-1]
        self.url = "https://submit.editorialmanager.com/EXAMPLE/d1"
        self.done = list(range(1, step))
        self.actions, self.options = [], []
        self.override, self.reads, self.redirect_at = {}, 0, None
        self.stuck = False
        self.dropdown = None
        self.duplicate, self.delay = False, 0
        self.fields = dict(files=[], slot="", title=data["title"], abstract=data["abstract"],
                           keywords="alpha; beta", authors=[], primary="", editing=False,
                           classifications=[], funding="", data_answer="", data_reason="",
                           data_statement="", field="")
        self.fields["article-type"] = ""
        self.unit = data["authors"][0]["affiliations"][0]
        self.menus = {"article-type": [data["article_type"]], "slot": list(data["files"]),
                      "roles": [r.replace("–", "—") for r in ROLES],
                      "institution": [self.unit["ringgold_match"] or self.unit["name_en"]],
                      "primary": [a["email"] for a in data["authors"]],
                      "classifications": data["classifications"],
                      **{k: [data[k]] for k in ("data_answer", "data_reason", "field")}}

    def run(self, out, start, end):
        import elsevier_nse_assist as cli
        with (patch.object(subprocess, "run", self.call),
              patch.object(cli.time, "sleep")):
            cli.main(["--payload", str(out / "portal_payload.json"), "--page", "fixture",
                      "--authorized", "--from-step", str(start), "--to-step", str(end)])

    def call(self, argv, **kwargs):
        import elsevier_nse_assist as cli
        assert kwargs["shell"] is False and argv[:2] == ["orca", "browser"]
        assert argv[argv.index("--page")+1] == "fixture"
        assert "@example.test" not in str(argv)
        result = True
        if cli.SNAPSHOT in argv:
            self.reads += 1
            if self.delay:
                self.delay -= 1
                if not self.delay:
                    self.step, self.page_id = 3, "metadata"
                    if 2 not in self.done:
                        self.done.append(2)
            kinds = dict(cli.CONTROLS.get(self.step, {}), **{"continue": "click"})
            result = dict(url=self.url, page_id=self.page_id, step=self.step, done=self.done,
                          controls={k: dict(id=k, kind=v) for k, v in kinds.items()}, list_id="options",
                          journal=self.data["journal"], journal_id=self.data["journal_id"],
                          draft_id=self.data["draft_id"], logged_in=True, login=False,
                          registration=False, verification=False, terms=False, pending=False,
                          ambiguous=False, fields=self.fields, options=self.options, dropdown=self.dropdown)
            result.update(self.override)
            if self.reads == self.redirect_at:
                result.update(step=8, page_id="review", done=list(range(1, 8)))
        else:
            assert argv[argv.index("--expect-url")+1] == self.url
            if argv[2] == "eval":
                assert "scrollIntoView" in argv[argv.index("--expression")+1]
            else:
                self.interact(argv, kwargs["input"])
        return subprocess.CompletedProcess(argv, 0, stdout=json.dumps({"result": result}))

    def interact(self, argv, stdin):
        import elsevier_nse_assist as cli
        selector = argv[argv.index("--selector")+1]
        fields = self.fields
        if "[role=option]" in selector:
            key = self.dropdown
            label = self.options[int(selector.split('"')[-2])]["label"]
            if key == "institution":
                fields["affiliations"].append(self.unit)
            elif key in ("roles", "classifications"):
                fields[key].append(label)
            else:
                fields[key] = label
            self.dropdown, self.options = None, []
            return
        key = selector.split('"')[-2]
        self.actions.append(key)
        if key == "continue":
            assert selector.startswith("xpath=") and "='save and continue'" in selector
            if self.stuck:
                return
            self.done.append(self.step)
            if self.step == 2:
                self.delay, self.page_id = 2, "extraction-in-progress"
            else:
                self.step += 1
                self.page_id = (cli.PAGES + ("review",))[self.step-1]
        elif key == "file":
            name = Path(argv[argv.index("--files")+1]).name
            fields["files"].append(dict(slot=fields["slot"], name=name, delete=True))
        elif key == "add-author":
            fields.update(first_name="", middle_name="", last_name="", email="", editing=True,
                          roles=[], affiliations=[])
        elif key == "save-author":
            fields["authors"].append({k: fields[k] for k in
                                      ("first_name", "middle_name", "last_name", "email",
                                       "affiliations", "roles")})
            fields["editing"] = False
        elif key in self.menus:
            assert self.dropdown is None
            self.dropdown = key
            labels = self.menus[key] * (2 if self.duplicate else 1)
            self.options = [dict(id=str(i), label=x, selected=False, country=self.unit["country"],
                                 city=self.unit["city"]) for i, x in enumerate(labels)]
        else:
            assert argv[2] == "fill" and "--value-stdin" in argv
            fields[key] = stdin.removesuffix("\n")
