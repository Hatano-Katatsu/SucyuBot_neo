"use strict";

// 主题切换：跟随系统 / 浅色 / 深色 三态循环，写 localStorage 并同步 data-theme。
// 初始值在 <head> 里由本脚本立刻落定，避免首屏闪烁。
(function initThemeToggle() {
  const KEY = "sucyubot-theme";
  const MODES = ["system", "light", "dark"];
  const LABELS = { system: "系统", light: "浅色", dark: "深色" };

  function stored() {
    try {
      const value = window.localStorage.getItem(KEY);
      return MODES.includes(value) ? value : "system";
    } catch (err) {
      return "system";
    }
  }

  function apply(mode) {
    const root = document.documentElement;
    if (mode === "system") root.removeAttribute("data-theme");
    else root.setAttribute("data-theme", mode);
    try { window.localStorage.setItem(KEY, mode); } catch (err) { /* 隐私模式下忽略 */ }
    const button = document.getElementById("theme-toggle");
    if (!button) return;
    const label = button.querySelector(".theme-toggle-label");
    if (label) label.textContent = LABELS[mode];
    button.dataset.themeMode = mode;
  }

  apply(stored());

  const button = document.getElementById("theme-toggle");
  if (button) {
    button.addEventListener("click", () => {
      const next = MODES[(MODES.indexOf(stored()) + 1) % MODES.length];
      apply(next);
    });
  }
}());

// 设置页增强：关键词过滤 + 分组目录跳转 + 分组默认平铺。
// 只做纯展示层过滤（切换 .is-filtered-out），不改动 hidden/disabled，
// 因此不影响表单提交、条件字段折叠与未保存修改检测。
(function initSettingsEnhance() {
  const form = document.getElementById("config-form");
  const search = document.getElementById("settings-search");
  const toc = document.getElementById("settings-toc");
  if (!form) return;

  const sections = () => Array.from(form.querySelectorAll(":scope > details.config-section"));

  function sectionTitle(section) {
    const summary = section.querySelector(":scope > summary");
    return summary ? summary.textContent.trim() : "";
  }

  // 默认平铺：把分组全部展开，让设置页读起来是「目录 + 平铺内容」而不是一摞折叠框。
  // 用户手动收起过的分组在本次渲染内尊重其选择（标记存在 dataset 上）。
  function flattenAll() {
    sections().forEach(section => {
      if (section.dataset.userToggled === "1") return;
      section.open = true;
    });
  }

  form.addEventListener("toggle", event => {
    const section = event.target;
    if (!section || !section.matches || !section.matches("details.config-section")) return;
    if (section.dataset.autoOpened === "1") {
      delete section.dataset.autoOpened;
      return;
    }
    section.dataset.userToggled = "1";
  }, true);

  function buildToc() {
    if (!toc) return;
    const list = sections();
    toc.textContent = "";
    list.forEach(section => {
      const title = sectionTitle(section);
      if (!title) return;
      const button = document.createElement("button");
      button.type = "button";
      button.className = "settings-toc-link";
      button.textContent = title;
      button.addEventListener("click", () => {
        section.dataset.autoOpened = "1";
        section.open = true;
        section.scrollIntoView({ behavior: "smooth", block: "start" });
      });
      toc.appendChild(button);
    });
    toc.hidden = list.length === 0;
  }

  function fieldText(wrap) {
    const control = wrap.querySelector("input, select, textarea");
    return `${wrap.textContent || ""} ${control ? control.name || "" : ""}`.toLowerCase();
  }

  function applyFilter() {
    const query = (search ? search.value : "").trim().toLowerCase();
    sections().forEach(section => {
      let visible = 0;
      section.querySelectorAll(".field-wrap").forEach(wrap => {
        const matched = !query || fieldText(wrap).includes(query);
        wrap.classList.toggle("is-filtered-out", !matched);
        if (matched) visible += 1;
      });
      section.classList.toggle("is-filtered-out", Boolean(query) && visible === 0);
      if (query && visible > 0) {
        section.dataset.autoOpened = "1";
        section.open = true;
      }
    });
  }

  function refresh() {
    flattenAll();
    buildToc();
    applyFilter();
  }

  if (search) search.addEventListener("input", applyFilter);

  refresh();

  // renderConfig 会整体重建 #config-form，重建后重新生成目录并套用当前过滤词。
  if (typeof MutationObserver === "function") {
    new MutationObserver(refresh).observe(form, { childList: true });
  }
}());
