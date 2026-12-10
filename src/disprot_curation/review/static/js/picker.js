// A term picker with suggestions as you type (ARIA combobox): arrows move, Enter picks, Escape closes.

import { api, clear, el } from "./common.js";

let pickerCount = 0;

// ontology: "IDPO,GO" or "ECO". Returns { node, value() } where value() is the picked term or null.
export function termPicker({ label, ontology, current, hint }) {
  const n = ++pickerCount;
  const inputId = `picker-${n}`;
  const listId = `picker-${n}-list`;
  let picked = current && current.term_id ? current : null;
  let options = [];
  let active = -1;
  let timer = null;
  let asked = 0;

  const input = el("input", {
    id: inputId, type: "text", role: "combobox", "aria-autocomplete": "list", "aria-expanded": "false",
    "aria-controls": listId, autocomplete: "off", spellcheck: "false",
    placeholder: "Type to search",
  });
  const list = el("ul", { id: listId, role: "listbox", class: "picker-list", hidden: true, "aria-label": label });
  const shown = el("p", { class: "picked muted" });
  const show = () => {
    shown.textContent = picked ? `Picked: ${picked.term_id} ${picked.term_name}` : "Nothing picked yet.";
    input.value = picked ? picked.term_name : "";
  };

  const close = () => {
    list.hidden = true;
    input.setAttribute("aria-expanded", "false");
    input.removeAttribute("aria-activedescendant");
    active = -1;
  };
  const choose = (term) => {
    picked = term;
    show();
    close();
    input.dispatchEvent(new CustomEvent("picked", { bubbles: true, detail: term }));
  };
  const highlight = (i) => {
    active = i;
    [...list.children].forEach((li, k) => li.setAttribute("aria-selected", String(k === i)));
    if (i >= 0 && list.children[i]) {
      input.setAttribute("aria-activedescendant", list.children[i].id);
      list.children[i].scrollIntoView({ block: "nearest" });
    }
  };
  const render = () => {
    clear(list);
    options.forEach((term, k) => {
      const li = el("li", { id: `${listId}-${k}`, role: "option", "aria-selected": "false" },
        el("span", { class: "opt-name" }, term.term_name),
        el("span", { class: "opt-meta" }, `${term.term_id} · ${term.term_namespace || term.term_ontology}`
          + (term.n_regions ? ` · used ${term.n_regions}×` : "")));
      li.addEventListener("mousedown", (event) => {
        event.preventDefault();
        choose(term);
      });
      list.append(li);
    });
    if (!options.length) list.append(el("li", { class: "opt-none", role: "option", "aria-disabled": "true" }, "No match"));
    list.hidden = false;
    input.setAttribute("aria-expanded", "true");
    highlight(options.length ? 0 : -1);
  };
  const search = async () => {
    const q = input.value.trim();
    if (q.length < 2) {
      close();
      return;
    }
    const mine = ++asked;
    try {
      const data = await api(`/api/terms?${new URLSearchParams({ q, ontology })}`);
      if (mine !== asked) return;
      options = data.terms || [];
      render();
    } catch {
      close();
    }
  };

  input.addEventListener("input", () => {
    clearTimeout(timer);
    timer = setTimeout(search, 200);
  });
  input.addEventListener("keydown", (event) => {
    if (event.key === "ArrowDown" || event.key === "ArrowUp") {
      event.preventDefault();
      if (list.hidden) {
        search();
        return;
      }
      const step = event.key === "ArrowDown" ? 1 : -1;
      if (options.length) highlight((active + step + options.length) % options.length);
    } else if (event.key === "Enter") {
      if (!list.hidden && active >= 0 && options[active]) {
        event.preventDefault();
        choose(options[active]);
      }
    } else if (event.key === "Escape") {
      if (!list.hidden) {
        event.preventDefault();
        event.stopPropagation();
        close();
        show();
      }
    }
  });
  input.addEventListener("blur", () => setTimeout(() => {
    close();
    show();
  }, 100));
  show();

  const node = el("div", { class: "picker" }, el("label", { for: inputId }, label),
    el("div", { class: "picker-box" }, input, list), shown, hint ? el("p", { class: "hint muted small" }, hint) : null);
  return { node, value: () => picked };
}
