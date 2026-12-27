"use strict";
const byId = id => document.getElementById(id);
const left = byId("left"), right = byId("right");
const message = text => byId("status").textContent = text;
const pending = "草稿待作者确认 · 题名、署名、贡献、批准、问责、基金、利益冲突均须人工核实";
let state, paper, tab, sequence = 0, dragged;
function add(parent, tag, text = "") {
  const el = document.createElement(tag);
  el.textContent = text;
  parent.append(el);
  return el;
}
function group(parent, cls = "bar") {
  const el = add(parent, "div");
  el.className = cls;
  return el;
}
function button(parent, label, handler, primary = false) {
  const b = add(parent, "button", label);
  if (primary) b.className = "primary";
  b.onclick = handler;
}
function input(parent, label, obj, key, change = () => {}, choices = null) {
  const wrap = add(parent, "label", label);
  const field = add(wrap, choices ? "select" : "input");
  field.name = key;
  if (choices) choices.forEach(v => add(field, "option", v));
  const flag = typeof obj[key] === "boolean", list = Array.isArray(obj[key]);
  if (flag) {
    field.type = "checkbox";
    field.checked = obj[key];
  } else field.value = list ? obj[key].join(", ") : obj[key] || "";
  field.oninput = () => {
    obj[key] = flag ? field.checked : list ?
      field.value.split(/[,，]/).map(x => x.trim()).filter(Boolean) : field.value;
    change();
  };
  return field;
}
async function api(path, params = {}) {
  const response = await fetch("/" + path, {method:"POST", headers:{"Content-Type":"application/json"},
    body:JSON.stringify({revisions:state?.revisions, paper, ...params})});
  const result = await response.json();
  if (!response.ok) throw Error(result.error || "本地请求失败");
  return result;
}
window.onunhandledrejection = event => message(event.reason.message);
const nameOf = p => [p.first_name, p.middle_name, p.last_name].filter(Boolean).join(" ") || p.name_zh;
const person = id => state.registry.authors.find(x => x.author_id === id);
const unit = id => state.registry.affiliations.find(x => x.affiliation_id === id);
function bindings(parent, ids, update) {
  const row = group(parent);
  ids.forEach((id, i) => button(row, (i + 1) + " " + (unit(id)?.name_en || id) + " ×",
    () => update(ids.filter(x => x !== id))));
  const picker = add(row, "select");
  add(picker, "option", "按顺序添加机构").value = "";
  for (const item of state.registry.affiliations) {
    if (!ids.includes(item.affiliation_id))
      add(picker, "option", item.name_en).value = item.affiliation_id;
  }
  picker.onchange = () => { if (picker.value) update([...ids, picker.value]); };
}
async function saveRegistry(registry) {
  document.querySelector("main").inert = true;
  message("正在保存主库…");
  try { state = await api("registry", {registry}); }
  finally { document.querySelector("main").inert = false; }
  show(tab);
  message("主库已保存 · 单篇排座需单独保存");
}
const unitFields = {name_en:"英文原文",department:"科室",hospital:"医院",university:"大学",
  city:"城市",province:"省",postal_code:"邮编",country:"国家",aliases_zh:"中文别名（逗号分隔）",notes:"备注"};
const personFields = {first_name:"名",middle_name:"中间名",last_name:"姓",name_zh:"中文姓名",
  degrees:"学位（逗号分隔）",email:"邮箱",orcid:"ORCID",
  corresponding_address:"通讯地址（可选，默认当篇首挂单位）",initials_override:"自定义缩写",notes:"备注"};
function registryView(people) {
  const key = people ? "authors" : "affiliations";
  const id = people ? "author_id" : "affiliation_id";
  const rows = state.registry[key], title = people ? "作者" : "机构";
  const save = values => saveRegistry({...state.registry, [key]:values});
  const form = add(left, "div");
  function editor(parent, draft, existing = false) {
    const fields = group(parent, "grid");
    draft[id] ??= crypto.randomUUID();
    input(fields, "稳定 ID", draft, id).readOnly = existing;
    for (const [k, label] of Object.entries(people ? personFields : unitFields)) {
      draft[k] ??= ["degrees","aliases_zh"].includes(k) ? [] : "";
      input(fields, label, draft, k);
    }
    if (people) {
      draft.default_affiliation_ids ??= [];
      const box = add(parent, "div");
      function bind(ids) {
        draft.default_affiliation_ids = ids;
        box.replaceChildren();
        add(box, "h3", ids.length ? "默认机构" : "待办 · 尚未绑定机构");
        bindings(box, ids, bind);
      }
      bind(draft.default_affiliation_ids);
    }
  }
  function edit(item = {}, existing = false) {
    const draft = structuredClone(item);
    form.replaceChildren();
    add(form, "h2", (existing ? "编辑" : "新增") + title);
    editor(form, draft, existing);
    const bar = group(form);
    button(bar, "确认保存" + title, () => save(existing ?
      rows.map(x => x[id] === draft[id] ? draft : x) : [...rows, draft]), true);
    button(bar, "新建", () => edit());
  }
  edit();
  if (people) {
    add(left, "h3", "微信粘贴 · 单人或多人");
    const paste = add(left, "textarea");
    paste.placeholder = "每人以姓名开头，接邮箱、ORCID、已登记单位。多人建议用空行分隔。";
    const batch = add(left, "div");
    let generation = 0;
    paste.oninput = () => {
      generation++;
      batch.replaceChildren();
    };
    button(left, "逐人解析预览", async () => {
      const request = ++generation;
      batch.replaceChildren();
      const drafts = await api("parse-batch", {text:paste.value});
      if (request !== generation || !batch.isConnected) return;
      message("尚未入库 · 请对照原文逐人核对姓名、联系方式和单位");
      const checks = drafts.map((draft, i) => {
        const card = add(batch, "article");
        add(card, "h3", "待核作者 " + (i + 1) + " / " + drafts.length);
        editor(card, draft);
        const check = add(add(card, "label", "已核对本条建档信息"), "input");
        check.type = "checkbox";
        card.oninput = event => { if (event.target !== check) check.checked = false; };
        card.addEventListener("click", event => {
          if (event.target.closest("button")) check.checked = false;
        }, true);
        return check;
      });
      button(batch, "确认批量入库（" + drafts.length + " 人）", () => {
        if (!checks.every(check => check.checked)) return message("请先逐人核对建档信息");
        return save([...rows, ...drafts]);
      }, true);
    });
    left.append(batch);
  } else {
    add(left, "h3", "统一国家后缀");
    add(left, "p", "按各机构国家字段追加，已含该后缀的跳过。请检查同义名称。");
    const box = add(left, "div");
    button(left, "预览变更", () => {
      box.replaceChildren();
      const updated = rows.map(x => {
        const country = x.country?.trim();
        if (!country || x.name_en.trim().toLowerCase().endsWith(country.toLowerCase())) return x;
        const name_en = x.name_en + ", " + country;
        add(box, "pre", x.name_en + "\n→ " + name_en);
        return {...x, name_en};
      });
      if (box.childElementCount) button(box, "确认统一后缀", () => save(updated), true);
      else add(box, "p", "没有待追加项");
    });
  }
  add(right, "h2", title + "库 · " + rows.length);
  for (const item of rows) {
    const card = add(right, "article");
    add(card, "strong", people ? nameOf(item) : item.name_en);
    if (people) add(card, "p", item.default_affiliation_ids?.map(x => unit(x).name_en).join(" / ")
      || "待办 · 尚未绑定机构");
    const bar = group(card);
    button(bar, "编辑", () => edit(item, true));
    button(bar, "删除", () => {
      if (confirm("确认从主库删除此记录？请先检查其他稿件的引用。"))
        return save(rows.filter(x => x[id] !== item[id]));
    });
  }
}
async function refresh() {
  const current = ++sequence;
  right.replaceChildren();
  try {
    const data = await api("preview");
    if (current !== sequence) return;
    add(right, "h2", "投稿预览 · 待核");
    if (data.todo.length) add(right, "p", data.todo.join(" / "));
    add(right, "h3", "抬头与单位");
    const block = add(right, "article");
    const line = add(block, "p");
    data.authors.forEach((row, i) => {
      add(line, "span", (i ? ", " : "") + row.display);
      add(line, "sup", row.marks);
    });
    for (const item of data.byline_lines) {
      const row = add(block, "div");
      if (item.mark) add(row, "sup", item.mark);
      if (!item.text) add(row, "br");
      else add(row, item.bold ? "strong" : "span", (item.mark ? " " : "") + item.text);
    }
    if (paper.show_draft_banner) add(block, "small", "文末显示草稿待确认提示");
    for (const [key, title] of Object.entries({credit_list:"CRediT 建议",
      narrative:"自然段建议", portal:"门户速填", wechat:"微信核对"})) {
      add(right, "h3", title);
      add(right, "pre", data[key]);
    }
    button(right, "复制微信核对文案", async () => {
      await navigator.clipboard.writeText(data.wechat);
      message("草稿已复制，请核对收件范围");
    });
    add(right, "h3", "ICMJE · 每人四项待核");
    for (const row of data.authors) add(right, "p", row.full + " · " + Object.keys(row.icmje).join(" / "));
  } catch (e) { if (current === sequence) add(right, "p", e.message); }
}
function paperView() {
  add(left, "h2", "单篇排座");
  add(left, "p", "选择作者，拖动排序，绑定单位，勾选共一和通讯。核对右侧贡献建议后保存排座单。");
  if (!state.registry.authors.length) {
    button(left, "前往作者库建档或粘贴", () => show("people"));
  }
  input(left, "题名", paper, "manuscript_title", refresh);
  input(left, "短题名", paper, "short_title", refresh);
  const options = group(left), preset = paper.journal_preset;
  input(options, "审稿 ", paper, "blind_mode", refresh, ["single_blind","double_blind"]);
  input(options, "贡献 ", paper, "contribution_style", refresh, ["credit_list","narrative","both"]);
  input(options, "上标 ", preset, "affiliation_style", refresh, ["alpha","numeric"]);
  input(options, "署名 ", preset, "name_style", refresh, ["full","initials"]);
  input(options, "隐藏唯一共用机构上标", preset, "hide_single_affiliation", refresh);
  paper.show_draft_banner ??= false;
  input(options, "主稿显示草稿提示", paper, "show_draft_banner", refresh);
  add(left, "h3", "拖动作者行排序");
  const seats = paper.authors;
  const picker = add(left, "select");
  add(picker, "option", "选择作者加入").value = "";
  for (const p of state.registry.authors)
    if (!seats.some(x => x.author_id === p.author_id))
      add(picker, "option", nameOf(p)).value = p.author_id;
  picker.onchange = () => {
    if (!picker.value) return;
    seats.push({author_id:picker.value, co_first:false, corresponding:false});
    show("paper");
  };
  seats.forEach((seat, i) => {
    const card = add(left, "article"), p = person(seat.author_id);
    card.draggable = true;
    card.ondragstart = event => { dragged = i; event.dataTransfer.setData("text/plain", String(i)); };
    card.ondragend = () => { dragged = undefined; };
    card.ondragover = event => event.preventDefault();
    card.ondrop = event => {
      event.preventDefault();
      if (dragged === undefined) return;
      seats.splice(i, 0, seats.splice(dragged, 1)[0]);
      dragged = undefined;
      show("paper");
    };
    const bar = group(card);
    add(bar, "strong", "⠿ " + (i + 1) + " " + (p ? nameOf(p) : seat.author_id));
    input(bar, "共一", seat, "co_first", refresh);
    input(bar, "通讯", seat, "corresponding", refresh);
    button(bar, "移出", () => { seats.splice(i, 1); show("paper"); });
    bindings(card, seat.affiliations_override ?? p?.default_affiliation_ids ?? [], ids => {
      seat.affiliations_override = ids;
      show("paper");
    });
    if (seat.affiliations_override) button(card, "恢复默认单位", () => {
      delete seat.affiliations_override;
      show("paper");
    });
    const roles = add(card, "details");
    add(roles, "summary", seat.contribution_roles_override ? "已覆写贡献" : "覆写自动建议");
    const checks = group(roles);
    for (const role of state.roles) {
      const check = add(add(checks, "label", role), "input");
      check.type = "checkbox";
      check.checked = seat.contribution_roles_override?.includes(role) || false;
      check.onchange = () => {
        const list = seat.contribution_roles_override || [];
        seat.contribution_roles_override = check.checked ? [...list, role] : list.filter(x => x !== role);
        roles.firstChild.textContent = "已覆写贡献";
        refresh();
      };
    }
    button(roles, "恢复建议", () => { delete seat.contribution_roles_override; show("paper"); });
  });
  add(left, "p", "源稿 · " + (state.source || "生成前需用 --source 指定 DOCX"));
  const bar = group(left);
  button(bar, "保存排座单", async () => {
    state = await api("paper");
    message("排座单已保存 · " + pending);
  });
  button(bar, "生成 Word 投稿包", async () => {
    message("正在检查字段与生成草稿…");
    const result = await api("generate");
    message("草稿版本 " + result.version + "\n" + result.review + " 仅主稿按盲态处理，标题页及信件含身份。");
  }, true);
  refresh();
}
function show(id) {
  tab = id;
  sequence++;
  left.replaceChildren();
  right.replaceChildren();
  message(state.registry_available ? pending : "未发现主库，请用 --registry 指定私密 JSON 文件");
  for (const b of document.querySelectorAll("nav button")) b.setAttribute("aria-pressed", b.id === id);
  if (tab === "paper") paperView();
  else registryView(tab === "people");
}
for (const b of document.querySelectorAll("nav button")) b.onclick = () => show(b.id);
api("state").then(data => {
  state = data;
  paper = structuredClone(state.paper);
  show("paper");
});
