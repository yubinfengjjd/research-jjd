"""Prepare an offline plan or assist an explicitly authorized NSE draft through step 7."""
import argparse
import json
from pathlib import Path
import re
import subprocess
import sys
import time

if __name__ == "__main__":
    sys.dont_write_bytecode = True

from author_model import require
from portal_bundle import SLOTS, check_draft_id, read, validate

# Read only the current submission form. Never accept selectors or code from the payload.
SNAPSHOT = r"""(() => {
 if (location.origin !== 'https://submit.editorialmanager.com' || location.search || location.hash ||
     location.username || location.password) return null;
 const all = (s, p=document) => [...p.querySelectorAll(s)];
 const shown = e => e.getClientRects().length && getComputedStyle(e).visibility !== 'hidden';
 const visible = (s, p) => all(s,p).filter(shown);
 const one = a => a.length === 1 ? a[0] : null;
 const main = one(visible('main,[role=main]'));
 if (!main) return null;
 const text = e => (e?.innerText || '').trim();
 const clean = s => s.replace(/\s+/g,' ').replace(/\s*\*$/,'').trim().toLowerCase();
 const label = e => clean(e.getAttribute('aria-label') || text(e.labels?.[0]) || text(e));
 const route = location.pathname.match(/^\/([\w-]+)\/(?:submissions?\/)?([\w-]+)(?:\/[\w-]+)?\/?$/);
 if (!route) return null;
 const headings = ['article type','files','metadata','authors','funding','classifications','data','review'];
 const aliases = {'upload files':'files','manuscript details':'metadata','article details':'metadata',
   'data availability':'data','additional information':'data','review and submit':'review',
   'select article type':'article type','author details':'authors','subject classifications':'classifications'};
 const title = e => {
   const s = clean(text(e)).replace(/^(?:step )?\d+[. :–-]+/,'').replace(/\s+done$/,'');
   return aliases[s] || s;
 };
 const h = one(visible('h1',main));
 const extracting = /^(extraction in progress|extracting metadata)$/.test(title(h));
 const step = extracting ? 2 : headings.indexOf(title(h))+1;
 if (!step) return null;
 const page_id = extracting ? 'extraction-in-progress' : headings[step-1].replace(' ','-');
 const progress = visible('nav li,[aria-label*="progress" i] li,[aria-label*="steps" i] li');
 const done = progress.filter(x=>/\bdone$/i.test(text(x)) || visible('[aria-label="Done" i]',x).length)
                      .map(x=>headings.indexOf(title(x))+1);
 const active = visible('[aria-current=step]');
 const journal = text(one(visible('[aria-label="Journal" i],[aria-label="Journal name" i],.journal-name')));
 const buttons = visible('button,a,[role=button]');
 // Read instructions and accessible names, never manuscript values or menu options.
 const hints = [];
 function inspect(e) {
   if (e.matches('script,style,template,[role=listbox],[role=option]')) return;
   hints.push(e.getAttribute('aria-label') || '', e.getAttribute('title') || '');
   for (const attr of ['aria-labelledby','aria-describedby']) {
     for (const id of (e.getAttribute(attr) || '').split(/\s+/).filter(Boolean))
       hints.push(text(document.getElementById(id)));
   }
   if (e.matches('input,textarea,select,[role=textbox],[contenteditable=true]')) return;
   for (const child of e.childNodes) {
     if (child.nodeType===3) hints.push(child.textContent);
     else if (child.nodeType===1 && shown(child)) inspect(child);
   }
 }
 inspect(main);
 const hazard = clean([...hints,...visible('h1,h2,h3,[role=alert],legend').map(label),
                       ...visible('button,[role=button]').flatMap(e=>[text(e),label(e)])].join(' '));
 if (/\b(?:start|create|begin|initiate)\s+(?:a\s+)?(?:new\s+)?(?:submission|draft)\b|\bnew submission\b/.test(hazard))
   return null;
 const lists = visible('[role=listbox]');
 const state = {url:location.href, page_id, step, done, journal, journal_id:route[1], draft_id:route[2],
   logged_in:buttons.some(e=>/^(sign out|log out|logout)$/.test(label(e))),
   login:!!visible('input[type=password]').length || /\b(?:sign|log)[ -]?in\b/.test(hazard),
   registration:/\b(?:registration|register|sign[ -]?up|create (an )?account)\b/.test(hazard),
   verification:/\b(?:captcha|verify|verification|authenticate|one.time code)\b/.test(hazard) ||
     !!visible('iframe[src*="captcha" i],input[autocomplete=one-time-code],.g-recaptcha').length,
   terms:/\bterms\b|user agreement|\b(i|you) (agree|accept|declare|certify|consent)|no competing interests/.test(hazard),
   pending:!!visible('[aria-invalid=true],[aria-busy=true]',main).length ||
     (step!==8 && !!visible('input[type=checkbox],[role=checkbox],input[type=radio],[role=radio]',main).length),
   ambiguous:lists.length>1 || !!visible('[role=alert],[role=dialog],dialog[open]').length ||
     (active.length>0 && (active.length!==1 || title(active[0])!==headings[step-1])),
   fields:{}, controls:{}, dropdown:null, options:[]};
 if (step===8 || extracting || !state.logged_in || state.login || state.registration ||
     state.verification || state.terms || state.ambiguous || state.pending) return state;
 const fields = state.fields;
 const names = {'article-type':'article type', slot:'file type',file:'upload file',title:'title',
   abstract:'abstract',keywords:'keywords','add-author':'add author', first_name:'first name',
   middle_name:'middle name',last_name:'last name',email:'email', institution:'institution',
   roles:'contributor roles',primary:'corresponding author','save-author':'save author',
   funding:'funding',classifications:'classifications',data_answer:'data availability',
   data_reason:'reason',data_statement:'data availability statement',field:'field',
   continue:'save and continue'};
 const controls = all('button,input,textarea,select,[role=button],[role=combobox],[role=textbox],[role=switch],'+
                      '[role=spinbutton],[role=slider],[contenteditable=true]',main)
    .filter(e=>e.type==='file' || (shown(e) && !['password','hidden'].includes(e.type)));
 if (controls.some(e=>e.tagName==='BUTTON' && /^(submit|confirm and submit|agree|accept)\b/.test(clean(text(e)))))
   return null;
 const list = one(lists);
 for (const [k,name] of Object.entries(names)) {
   const matches = controls.filter(e=>label(e)===name);
   if (matches.length>1) state.ambiguous=true;
   const e = one(matches);
   if (!e) continue;
   if (e.id && !e.disabled && e.getAttribute('aria-disabled')!=='true' &&
       all('[id]').filter(x=>x.id===e.id).length===1) {
     const kind = e.tagName==='BUTTON' ? 'click' : e.type==='file' ? 'upload' :
        e.tagName==='TEXTAREA' || ['email','text','search'].includes(e.type) ? 'fill' : '';
     if (kind && (['continue','add-author','save-author'].includes(k) ? clean(text(e))===name :
         kind!=='click' || e.getAttribute('aria-haspopup')==='listbox' || e.getAttribute('role')==='combobox'))
       state.controls[k]={id:e.id,kind};
   }
   fields[k] = e.tagName==='BUTTON' ? (clean(text(e))===name ? '' : text(e)) : e.value;
   if (list && list.id && e.getAttribute('aria-controls')===list.id) {
     if (state.dropdown) state.ambiguous=true;
     state.dropdown=k;
   }
 }
 // Unknown questions can silently submit a default answer even when untouched.
 for (const e of controls) {
   if (e.disabled || e.readOnly || e.getAttribute('aria-disabled')==='true') continue;
   if ((e.tagName==='BUTTON' || e.getAttribute('role')==='button') &&
       !e.getAttribute('aria-haspopup') && !e.hasAttribute('aria-pressed') &&
       !/^(yes|no)$|\bfunder\b|\bfunding\b|\bgrant\b|\?$/.test(label(e))) continue;
   if (!Object.values(state.controls).some(c=>c.id===e.id)) state.pending=true;
 }
 if (list) {
   state.list_id=list.id;
   state.options=visible('[role=option]',list).map(e=>({id:e.id,label:text(e),country:e.dataset.country||'',
     city:e.dataset.city||'',selected:e.getAttribute('aria-selected')==='true'}));
   if (!state.dropdown || all('[id]').filter(x=>x.id===list.id).length!==1) state.ambiguous=true;
 }
 const value = (p,key) => text(one(visible('[aria-label="'+key+'" i]',p)));
 const items = (p,key) => visible('[aria-label="'+key+'" i] li',p).map(text);
 const units = p => visible('[aria-label="Affiliations" i] li',p).map(e=>({
    name_en:value(e,'Institution') || text(e), city:value(e,'City'), country:value(e,'Country'),
    ringgold_match:e.dataset.ringgoldMatch||''}));
 if (step===2) {
   const group = one(visible('[aria-label="Uploaded files" i]',main));
   if (!group) return null;
   fields.files=visible('li,tr,[role=row]',group).filter(e=>!e.querySelector('th')).map(e=>{
     const name=value(e,'File name'), slot=value(e,'File type');
     if (!slot || !name) state.ambiguous=true;
     return {name,slot,delete:visible('button,[role=button]',e).some(b=>label(b)==='delete' ||
       label(b)===clean('Delete '+name))};
   });
   if (!fields.files.length && text(group) && !/^no files( uploaded)?$/i.test(text(group))) return null;
 }
 if (step===4) {
   const group=one(visible('[aria-label="Authors" i]',main));
   if (!group) return null;
   fields.authors=visible(':scope > li,:scope > [role=listitem],tbody tr',group).map(e=>({
     first_name:value(e,'First name'), middle_name:value(e,'Middle name'),last_name:value(e,'Last name'),
     email:value(e,'Email'),affiliations:units(e),roles:items(e,'Contributor roles')}));
   const editor=one(visible('form[aria-label="Author" i],[role=group][aria-label="Author" i]',main));
   if (!fields.authors.length && text(group) && !/^no authors$/i.test(text(group))) return null;
   fields.editing=!!editor;
   if (editor) {fields.affiliations=units(editor);fields.roles=items(editor,'Contributor roles');}
 }
 if (step===6) fields.classifications=items(main,'Selected classifications');
 return state;
})()"""
PAGES = ("article-type", "files", "metadata", "authors", "funding", "classifications", "data")
BUTTONS = {"continue": "save and continue", "add-author": "add author", "save-author": "save author"}
CONTROLS = {
    1: {"article-type": "click"},
    2: {"slot": "click", "file": "upload"},
    3: {key: "fill" for key in ("title", "abstract", "keywords")},
    4: {"add-author": "click", "first_name": "fill", "middle_name": "fill",
        "last_name": "fill", "email": "fill", "institution": "fill",
        "roles": "click", "primary": "click", "save-author": "click"},
    5: {"funding": "fill"},
    6: {"classifications": "click"},
    7: {"data_answer": "click", "data_reason": "click", "data_statement": "fill",
        "field": "click"},
}


def authorize(args, payload, start, end):
    require(args.authorized is True and not args.dry_run and args.page and
            re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_.:-]*", args.page),
            "Specify the authorized local page")
    require(1 <= start <= end <= 7 and payload["confirmed"] is True, "Check scope and facts")
    check_draft_id(payload["draft_id"])


def guard(session, state, step, writing=False):
    """Check identity and progress anew, even between opening a menu and selecting."""
    data = session.payload
    authorize(session.args, data, session.start, session.end)
    require(session.start <= step <= session.end and session.page == session.args.page,
            "Outside authorization")
    require(state["logged_in"] is True and all(state[k] is False for k in (
        "login", "registration", "verification", "terms", "pending", "ambiguous")),
        "Author action required")
    require(all(state[k] == data[k] for k in ("journal", "journal_id", "draft_id")),
            "Journal or draft changed")
    page, actual, done = state["page_id"], state["step"], state["done"]
    require(type(actual) is int and 1 <= actual <= 8 and isinstance(done, list)
            and all(type(n) is int and 1 <= n <= 7 for n in done)
            and len(set(done)) == len(done), "Unknown progress")
    require(page == (PAGES + ("review",))[actual-1] or
            (actual == 2 and page == "extraction-in-progress"), "Wrong page")
    origin = "https://submit.editorialmanager.com/"
    path = re.escape(data["journal_id"]) + r"/(?:submissions?/)?" + re.escape(data["draft_id"])
    require(re.fullmatch(re.escape(origin) + path + r"(?:/" + re.escape(page) + r")?/?",
                         state["url"]), "Wrong draft URL")
    require(set(range(1, actual)) <= set(done) <= set(range(1, actual + 1)),
            "Inconsistent completed steps")
    if writing:
        require(actual == step and page == PAGES[step-1] and step not in done,
                "Cannot write here")
        require(all(c["kind"] == ("click" if k == "continue" else CONTROLS[step].get(k))
                    for k, c in state["controls"].items()),
                "Question belongs to another step")
    else:
        require(actual == step or (session.advancing == step and actual == step + 1)
                or (step == 7 and actual == 8), "Unexpected navigation")


def receipt(session):
    state = session.read(7)
    require(state["page_id"] == "review" and sorted(state["done"]) == list(range(1, 8)),
            "Review incomplete")
    print(json.dumps(dict(draft_url=state["url"], done=sorted(state["done"]), submitted=False)))


def normalized(label):
    return re.sub(r"\s*[-‐‑‒–—−]\s*", "-", label).casefold()


def match(state, key, target):
    require(state["dropdown"] == key, "Wrong list")
    if key == "institution":
        label = target["ringgold_match"] or target["name_en"]
    else:
        label = target
    matches = []
    for item in state["options"]:
        if key == "roles":
            ok = normalized(item["label"]) == normalized(label)
        else:
            ok = item["label"] == label
        if ok and key == "institution" and not target["ringgold_match"]:
            ok = all(item[k] == target[k] for k in ("city", "country"))
        if ok:
            matches.append(item)
    require(len(matches) == 1, "Missing or ambiguous option")
    require(sum(x["id"] == matches[0]["id"] for x in state["options"]) == 1, "Duplicate option")
    return matches[0]


def element_id(value):
    require(isinstance(value, str) and re.fullmatch(r"[A-Za-z0-9_.:-]+", value),
            "Missing or unsupported control ID")
    return f'[id="{value}"]'


class Session:
    def __init__(self, args, payload, start, end):
        self.args, self.payload, self.start, self.end = args, payload, start, end
        self.page = args.page
        self.advancing = None
        self.root = args.payload.resolve().parent

    def snapshot(self):
        result = subprocess.run(["orca", "browser", "eval", "--page", self.page,
                                 "--expression", SNAPSHOT, "--json"], shell=False,
                                capture_output=True, encoding="utf8", timeout=15)
        require(result.returncode == 0, "Snapshot failed")
        envelope = json.loads(result.stdout)
        require(envelope.get("ok", True) is True, "Snapshot refused")
        state = envelope["result"]
        if isinstance(state, dict) and "value" in state and "url" not in state:
            state = state["value"]
        require(isinstance(state, dict), "No unique portal")
        return state

    def read(self, step):
        state = self.snapshot()
        guard(self, state, step)
        return state

    def _write(self, step, key, value=None, *, option=None, center=False):
        """Only mutation boundary. No caller-provided selectors, commands or code."""
        require(step in CONTROLS, "Invalid step")
        state = self.snapshot()
        guard(self, state, step, writing=True)
        action = "click" if key == "continue" else CONTROLS[step][key]
        extra, stdin = [], None
        if option is not None:
            require(key in {"article-type", "slot", "roles", "primary", "institution", "classifications",
                            "data_answer", "data_reason", "field"}, "Not a menu")
            item = match(state, key, option)
            require(item["selected"] is False, "Selection changed")
            selector = ('[role=listbox]' + element_id(state["list_id"]) +
                        ' [role=option]' + element_id(item["id"]))
            if center:
                action = "eval"
                extra = ["--expression", "document.querySelector(" + json.dumps(selector)
                         + ").scrollIntoView({block:'center'})"]
            else:
                action = "click"
        else:
            control = state["controls"][key]
            require(control["kind"] == action and state["dropdown"] is None,
                    "Unexpected control or open list")
            tag = {"fill": ":is(input[type=text],input:not([type]),input[type=email],"
                           "input[type=search],textarea)", "click": "button", "upload": "input[type=file]"}
            selector = ":is(main,[role=main]) " + tag[action] + element_id(control["id"])
            if key in BUTTONS:
                # A SPA can reuse the same button ID on review without changing the URL.
                selector = ("xpath=//*[self::main or @role='main']//button["
                            "translate(normalize-space(.),'ABCDEFGHIJKLMNOPQRSTUVWXYZ',"
                            f"'abcdefghijklmnopqrstuvwxyz')='{BUTTONS[key]}' and @id=\"{control['id']}\"]")
            elif action == "click":
                selector += ":is([aria-haspopup=listbox],[role=combobox])"
        if action == "fill":
            require(isinstance(value, str) and value.strip(), "Missing fill value")
            extra, stdin = ["--value-stdin"], value + "\n"
        elif action == "upload":
            validate(self.payload, self.root)
            slot = state["fields"]["slot"]
            require(value in self.payload["files"][slot], "Wrong file slot")
            require(all(row["name"] != value["name"] for row in state["fields"]["files"]),
                    "Upload already started")
            path = self.root / "Upload_Ready" / value["name"]
            require("," not in str(path), "Unsupported upload path")
            extra = ["--files", str(path)]
        if action != "eval":
            extra = ["--selector", selector, *extra]
        result = subprocess.run(["orca", "browser", action, "--page", self.page,
                                 "--expect-url", state["url"], *extra, "--json"],
                                shell=False, capture_output=True, input=stdin,
                                encoding="utf8", timeout=15)
        require(result.returncode == 0, "Interaction failed")
        response = json.loads(result.stdout)
        require(response.get("ok", True) is True and response.get("result") is not False
                and ("result" in response or "ok" in response), "Action refused")

    def fields(self, step):
        return self.read(step)["fields"]

    def advance(self, step, *, saved=False):
        """Never retry a click. Only read the next page, including beyond a partial range."""
        if not saved:
            self._write(step, "continue")
        self.advancing = step
        try:
            for _ in range(180 if step == 2 else 20):
                state = self.read(step)
                if state["step"] == step + 1:
                    require(step in state["done"], "Save not confirmed")
                    return
                time.sleep(0.5)
            raise ValueError("Step transition not confirmed")
        finally:
            self.advancing = None

    def choose(self, step, key, target):
        if key == "institution":
            self._write(step, key, target["ringgold_match"] or target["name_en"])
        else:
            self._write(step, key)
        item = match(self.read(step), key, target)
        if not item["selected"]:
            self._write(step, key, option=target, center=True)
            self._write(step, key, option=target)

    def sync(self, step, key, value, menu=False):
        if self.fields(step)[key] != value:
            if menu:
                self.choose(step, key, value)
            else:
                self._write(step, key, value)
            require(self.fields(step)[key] == value, "Readback mismatch")

    def files(self):
        expected = [(slot, item) for slot in SLOTS for item in self.payload["files"].get(slot, [])]

        def completed():
            rows = self.fields(2)["files"]
            pairs = [(r["slot"], r["name"]) for r in rows]
            require(len(pairs) == len(set(pairs)) and set(pairs) <= {
                (slot, item["name"]) for slot, item in expected}, "Unexpected upload")
            return {pair: row["delete"] is True for pair, row in zip(pairs, rows)}

        for slot, item in expected:
            pair = slot, item["name"]
            if pair not in completed():
                self.sync(2, "slot", slot, True)
                if pair not in completed():
                    self._write(2, "file", item)
            deadline = time.monotonic() + 90
            while not completed().get(pair):
                require(time.monotonic() < deadline, "Upload completion timeout")
                time.sleep(0.5)
        require(sum(completed().values()) == len(expected), "Incomplete upload")

    def multiple(self, step, key, values):
        def labels(items):
            return [normalized(x) if key == "roles" else x for x in items]

        def selected():
            current = labels(self.fields(step)[key])
            require(len(current) == len(set(current)) and set(current) <= set(labels(values)),
                    "Unexpected selection")
            return current

        for value in values:
            if labels([value])[0] not in selected():
                self.choose(step, key, value)
                require(labels([value])[0] in selected(), "Selection not saved")
        require(len(selected()) == len(values), "Incomplete selection")

    def authors(self):
        rows = self.payload["authors"]
        names = ("first_name", "middle_name", "last_name", "email")

        def check_prefix():
            existing = self.fields(4)["authors"]
            require(len(existing) <= len(rows), "Extra authors")
            for actual, row in zip(existing, rows):
                require(all(actual[k] == row[k] for k in names)
                        and actual["affiliations"] == row["affiliations"]
                        and sorted(map(normalized, actual["roles"])) == sorted(map(normalized, row["roles"])),
                        "Author order or details changed")
            return len(existing)

        primary = next(a["email"] for a in rows if a["author_id"] == self.payload["primary_id"])
        initial = self.fields(4)
        require(initial["editing"] is False and initial["primary"] in ("", primary),
                "Check author editor and primary contact")
        for i in range(check_prefix(), len(rows)):
            require(check_prefix() == i, "Author list changed")
            self._write(4, "add-author")
            require(self.fields(4)["editing"] is True, "No author editor")
            for key in names:
                self.sync(4, key, rows[i][key])
            for n, unit in enumerate(rows[i]["affiliations"], 1):
                self.choose(4, "institution", unit)
                require(self.fields(4)["affiliations"] == rows[i]["affiliations"][:n],
                        "Institution mismatch")
            self.multiple(4, "roles", rows[i]["roles"])
            self._write(4, "save-author")
            require(check_prefix() == i + 1, "Author not saved")
        require(self.fields(4)["primary"] in ("", primary), "Different primary")
        if not self.fields(4)["primary"]:
            self.sync(4, "primary", primary, True)
        require(check_prefix() == len(rows), "Byline changed")

    def run_step(self, step):
        state = self.read(step)
        if step in state["done"] and state["page_id"] != "extraction-in-progress":
            return
        data = self.payload
        if step == 1:
            self.sync(1, "article-type", data["article_type"], True)
        elif step == 2:
            extracting = state["page_id"] == "extraction-in-progress"
            if not extracting:
                self.files()
            self.advance(2, saved=extracting)
            return
        elif step == 3:
            for key in ("title", "abstract", "keywords"):
                self.sync(3, key, data[key])
        elif step == 4:
            self.authors()
        elif step == 5:
            self.sync(5, "funding", data["funding"])
        elif step == 6:
            self.multiple(6, "classifications", data["classifications"])
        elif step == 7:
            for key in ("data_answer", "data_reason", "data_statement", "field"):
                self.sync(7, key, data[key], key != "data_statement")
        else:
            raise ValueError("Invalid step")
        self.advance(step)


def main(argv=None):
    parser = argparse.ArgumentParser(allow_abbrev=False)
    parser.add_argument("--payload", type=Path, required=True)
    parser.add_argument("--page")
    parser.add_argument("--draft-id", help="Bind an unassigned bundle to an existing draft")
    for flag in ("step", "from-step", "to-step"):
        parser.add_argument("--" + flag, type=int, choices=range(1, 8))
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--authorized", action="store_true")
    args = parser.parse_args(argv)
    if args.step and (args.from_step or args.to_step):
        parser.error("Choose one step or a range")
    start, end = args.step or args.from_step or 1, args.step or args.to_step or 7
    try:
        require(start <= end, "Invalid range")
        data = validate(read(args.payload), args.payload.resolve().parent)
        if args.draft_id is not None:
            require(data["draft_id"] in (None, args.draft_id), "Cannot change bound draft")
            data["draft_id"] = check_draft_id(args.draft_id)
        if args.dry_run:
            print("Offline plan:", ", ".join(PAGES[start-1:end]))
            return 0
        authorize(args, data, start, end)
        session = Session(args, data, start, end)
        for step in range(start, end + 1):
            session.run_step(step)
        if end == 7:
            receipt(session)
        return 0
    except (OSError, ValueError, TypeError, KeyError, AttributeError, subprocess.SubprocessError):
        parser.exit(2, "Stopped. Check authorization, facts, files and page state locally.\n")


if __name__ == "__main__":
    main()
