const webapp = window.Telegram?.WebApp;
const initData = webapp?.initData || "";
const isLocalPreview = location.protocol === "file:";
const isStaticSite = Boolean(window.MARKET_STATIC);
let staticCatalog = null;
let staticState = null;
let staticAppliedScanning = true;
let settingsDirty = false;
let remoteSettingsLoaded = false;
const previewState = {
  all: false,
  scanning: true,
  all_currency: "all",
  all_min_ton: "7",
  all_min_stars: "125",
  all_max_ton: "",
  all_max_stars: "",
  selected: ["1"],
  listings: 529,
  filters: {},
  gifts: [
    { id: "1", name: "Plush Pepe", count: 248, image: "demo/plushpepe.webp" },
    { id: "2", name: "Heart Locket", count: 91, image: "demo/heartlocket.webp" },
    { id: "3", name: "Eternal Rose", count: 56, image: "demo/eternalrose.webp" },
    { id: "4", name: "Durov's Cap", count: 134, image: "demo/durovscap.webp" }
  ]
};
const list = document.getElementById("gift-list");
const search = document.getElementById("search");
const all = document.getElementById("watch-all");
const globalCurrency = document.getElementById("global-currency");
const globalMinTon = document.getElementById("all-min-ton");
const globalMinStars = document.getElementById("all-min-stars");
const globalMaxTon = document.getElementById("all-max-ton");
const globalMaxStars = document.getElementById("all-max-stars");
const notice = document.getElementById("notice");
const sort = document.getElementById("sort");
const panel = document.getElementById("filter-panel");
const catalogPanel = document.getElementById("catalog-panel");
const openCatalogButton = document.getElementById("open-catalog");
const recentList = document.getElementById("recent-list");
const recentSection = document.getElementById("recent-section");
const recentTab = document.getElementById("recent-tab");
const settingsTab = document.getElementById("settings-tab");
const recentRefresh = document.getElementById("recent-refresh");
const scanControl = document.getElementById("scan-control");
const scanToggle = document.getElementById("scan-toggle");
const pickerOverlay = document.getElementById("picker-overlay");
const pickerSheet = document.querySelector(".picker-sheet");
const pickerShade = document.querySelector(".picker-shade");
const pickerGrip = document.getElementById("picker-grip");
const pickerQuery = document.getElementById("picker-query");
const pickerList = document.getElementById("picker-list");
const themeButton = document.getElementById("theme-button");
const themeMenu = document.getElementById("theme-menu");
let traitOptions = { backdrops: [], patterns: [] };
let traitSelection = { backdrop: "", pattern: "" };
let pickerType = null;
let filterGift = null;
let filterGiftId = null;
let state = null;
let busy = false;
let closeTimer = null;
let gripStartY = null;
let gripDistance = 0;
let catalogOpen = false;
let currentView = "settings";

function setTheme(theme) {
  if (!["green", "brown", "peach", "blue"].includes(theme)) return;
  document.documentElement.dataset.theme = theme;
  document.querySelector('meta[name="theme-color"]').content =
    { green: "#101513", brown: "#171210", peach: "#1a1316", blue: "#101821" }[theme];
  for (const button of themeMenu.querySelectorAll("[data-theme]")) {
    button.setAttribute("aria-pressed", String(button.dataset.theme === theme));
  }
  try { localStorage.setItem("market-theme", theme); } catch (_) { /* file preview may block storage */ }
}

try { setTheme(localStorage.getItem("market-theme") || "green"); }
catch (_) { setTheme("green"); }

function closeThemeMenu() {
  themeMenu.hidden = true;
  themeButton.setAttribute("aria-expanded", "false");
}

themeButton.addEventListener("click", () => {
  themeMenu.hidden = !themeMenu.hidden;
  themeButton.setAttribute("aria-expanded", String(!themeMenu.hidden));
});
themeMenu.addEventListener("click", event => {
  const choice = event.target.closest("[data-theme]");
  if (choice) {
    const change = () => setTheme(choice.dataset.theme);
    if (document.startViewTransition && !matchMedia("(prefers-reduced-motion: reduce)").matches) {
      document.startViewTransition(change);
    } else change();
    closeThemeMenu();
  }
});
document.addEventListener("click", event => {
  if (!event.target.closest(".theme-wrap")) closeThemeMenu();
});

webapp?.ready();
webapp?.expand();

function showNotice(message) {
  notice.textContent = message;
  notice.hidden = !message;
}

function readGlobalLimits() {
  const minTon = globalMinTon.value.trim();
  const minStars = globalMinStars.value.trim();
  const ton = globalMaxTon.value.trim();
  const stars = globalMaxStars.value.trim();
  if (minTon && (!/^\d+(?:\.\d{1,9})?$/.test(minTon) || Number(minTon) < 7 || !Number.isFinite(Number(minTon)))) {
    throw new Error("Цена от TON должна быть не меньше 7.");
  }
  if (minTon && ton && Number(minTon) > Number(ton)) throw new Error("Цена от TON не может быть выше цены до TON.");
  if (ton && (!/^\d+(?:\.\d{1,9})?$/.test(ton) || Number(ton) < 7 || !Number.isFinite(Number(ton)))) {
    throw new Error("Цена до TON должна быть не меньше 7.");
  }
  if (stars && (!/^\d+$/.test(stars) || Number(stars) < 125 || !Number.isSafeInteger(Number(stars)))) {
    throw new Error("Цена до Stars должна быть целым числом не меньше 125.");
  }
  if (minStars && (!/^\d+$/.test(minStars) || Number(minStars) < 125 || !Number.isSafeInteger(Number(minStars)))) {
    throw new Error("Цена от Stars должна быть целым числом не меньше 125.");
  }
  if (minStars && stars && Number(minStars) > Number(stars)) throw new Error("Цена от Stars не может быть выше цены до Stars.");
  return { min_ton: minTon, max_ton: ton, min_stars: minStars, max_stars: stars };
}

async function api(path, body) {
  if (isStaticSite) {
    if (path.startsWith("/api/attributes")) {
      const id = new URL(path, location.href).searchParams.get("id");
      return staticCatalog.attributes[id] || { backdrops: [], patterns: [] };
    }
    if (path === "/api/watch") {
      settingsDirty = true;
      if (body.mode === "all") staticState.all = body.enabled;
      if (body.mode === "scanning") staticState.scanning = body.enabled;
      if (body.mode === "all_currency") staticState.all_currency = body.currency;
      if (body.mode === "all_limits") {
        staticState.all_min_ton = body.min_ton;
        staticState.all_min_stars = body.min_stars;
        staticState.all_max_ton = body.max_ton;
        staticState.all_max_stars = body.max_stars;
      }
      if (body.mode === "gift") {
        staticState.all = false;
        const selected = new Set(staticState.selected.map(String));
        if (body.enabled) selected.add(String(body.id));
        else selected.delete(String(body.id));
        staticState.selected = [...selected];
      }
      return { ok: true };
    }
    if (path === "/api/filter") {
      settingsDirty = true;
      staticState.filters[String(body.id)] = { max_ton: body.max_ton, max_stars: body.max_stars,
        backdrop_id: body.backdrop_id, pattern_id: body.pattern_id, currency: body.currency };
      return { ok: true };
    }
    return JSON.parse(JSON.stringify(staticState));
  }
  if (isLocalPreview) {
    if (path.startsWith("/api/attributes")) return {
      backdrops: [{ id: "10", name: "Изумрудный", center: "#42776d", edge: "#142f35" },
        { id: "11", name: "Синий", center: "#4b75aa", edge: "#1c2b54" },
        { id: "12", name: "Золотой", center: "#ad8746", edge: "#43321c" }],
      patterns: [{ id: "20", name: "Звёзды", image: "demo/stars.svg" },
        { id: "21", name: "Цветы", image: "demo/flowers.svg" }]
    };
    if (path === "/api/filter") {
      previewState.filters[body.id] = { max_ton: body.max_ton, max_stars: body.max_stars,
        backdrop_id: body.backdrop_id, pattern_id: body.pattern_id, currency: body.currency };
      return { ok: true };
    }
    if (path === "/api/watch") {
      if (body.mode === "all") previewState.all = body.enabled;
      if (body.mode === "scanning") previewState.scanning = body.enabled;
      if (body.mode === "all_currency") previewState.all_currency = body.currency;
      if (body.mode === "all_limits") {
        previewState.all_min_ton = body.min_ton;
        previewState.all_min_stars = body.min_stars;
        previewState.all_max_ton = body.max_ton;
        previewState.all_max_stars = body.max_stars;
      }
      if (body.mode === "gift") {
        previewState.all = false;
        const selected = new Set(previewState.selected);
        if (body.enabled) selected.add(body.id);
        else selected.delete(body.id);
        previewState.selected = [...selected];
      }
      return { ok: true };
    }
    return JSON.parse(JSON.stringify(previewState));
  }
  const response = await fetch(path, {
    method: body ? "POST" : "GET",
    headers: { "Authorization": `tma ${initData}`, ...(body ? { "Content-Type": "application/json" } : {}) },
    body: body ? JSON.stringify(body) : undefined,
    cache: "no-store"
  });
  const result = await response.json();
  if (!response.ok) throw new Error(result.error || "Не удалось загрузить данные");
  return result;
}

function render() {
  if (!state) return;
  const scanning = state.scanning !== false;
  document.getElementById("scan-state").textContent = isStaticSite && scanning !== staticAppliedScanning
    ? scanning ? "Поиск включится после применения" : "Поиск остановится после применения"
    : scanning ? "Поиск включён" : "Поиск остановлен";
  scanToggle.textContent = scanning ? "Остановить поиск" : "Начать поиск";
  scanToggle.disabled = busy;
  const selected = new Set(state.selected.map(String));
  document.getElementById("watch-count").textContent = state.all ? "ВСЕ" : String(selected.size);
  document.getElementById("seen-count").textContent = new Intl.NumberFormat("ru-RU").format(state.listings);
  document.getElementById("total-count").textContent = `${state.gifts.length} видов`;
  document.getElementById("selection-summary").textContent = state.all
    ? `Все ${state.gifts.length} коллекций под наблюдением`
    : selected.size ? `Выбрано ${selected.size} из ${state.gifts.length}` : "Пока ничего не выбрано";
  all.checked = state.all;
  all.disabled = busy;
  const allCurrency = ["all", "ton", "stars"].includes(state.all_currency) ? state.all_currency : "all";
  globalCurrency.querySelector(`input[value="${allCurrency}"]`).checked = true;
  globalCurrency.querySelectorAll("input").forEach(input => { input.disabled = busy; });
  globalMinTon.value = state.all_min_ton || "7";
  globalMinStars.value = state.all_min_stars || "125";
  globalMaxTon.value = state.all_max_ton || "";
  globalMaxStars.value = state.all_max_stars || "";
  globalMinTon.disabled = busy || allCurrency === "stars";
  globalMaxTon.disabled = busy || allCurrency === "stars";
  globalMinStars.disabled = busy || allCurrency === "ton";
  globalMaxStars.disabled = busy || allCurrency === "ton";
  const query = search.value.trim().toLocaleLowerCase("ru");
  const gifts = state.gifts.filter(g => g.name.toLocaleLowerCase("ru").includes(query));
  if (sort.value === "count-desc") gifts.sort((a, b) => b.count - a.count);
  else if (sort.value === "count-asc") gifts.sort((a, b) => a.count - b.count);
  else gifts.sort((a, b) => a.name.localeCompare(b.name, "ru"));
  list.replaceChildren();
  if (!gifts.length) {
    const empty = document.createElement("p");
    empty.className = "empty";
    empty.textContent = query ? "По этому запросу подарков нет" : "Коллекции пока не загружены";
    list.append(empty);
    return;
  }
  for (const gift of gifts) {
    const active = !state.all && selected.has(gift.id);
    const item = document.createElement("div");
    item.className = "gift-item";
    item.dataset.giftId = gift.id;
    const row = document.createElement("button");
    row.type = "button";
    row.className = `gift-row${active ? " selected" : ""}`;
    row.setAttribute("aria-pressed", String(active));
    row.setAttribute("aria-label", `${gift.name}, ${active ? "отслеживается" : "не отслеживается"}`);
    row.disabled = busy;
    const icon = document.createElement("span");
    icon.className = "gift-icon";
    icon.setAttribute("aria-hidden", "true");
    const picture = document.createElement("img");
    picture.src = gift.image || "gift-placeholder.svg";
    picture.alt = "";
    picture.loading = "lazy";
    picture.onerror = () => { picture.onerror = null; picture.src = "gift-placeholder.svg"; };
    icon.append(picture);
    const info = document.createElement("span");
    info.className = "gift-info";
    const name = document.createElement("span");
    name.className = "gift-name";
    name.textContent = gift.name;
    const sub = document.createElement("span");
    sub.className = "gift-sub";
    sub.textContent = `${new Intl.NumberFormat("ru-RU").format(gift.count)} лотов на продаже`;
    info.append(name, sub);
    const check = document.createElement("span");
    check.className = "check";
    check.setAttribute("aria-hidden", "true");
    check.textContent = active ? "✓" : "";
    row.append(icon, info, check);
    row.addEventListener("click", () => change({ mode: "gift", id: gift.id, enabled: !active }));
    const filter = document.createElement("button");
    filter.type = "button";
    filter.className = "filter-button";
    filter.textContent = "⚙";
    filter.title = `Фильтры: ${gift.name}`;
    filter.setAttribute("aria-label", `Фильтры: ${gift.name}`);
    filter.addEventListener("click", () => openFilters(gift));
    item.append(row, filter);
    if (filterGiftId === gift.id && !panel.hidden) item.append(panel);
    list.append(item);
  }
}

function setCatalogOpen(open) {
  catalogOpen = open;
  catalogPanel.hidden = !open;
  openCatalogButton.setAttribute("aria-expanded", String(open));
  openCatalogButton.classList.toggle("is-open", open);
  if (!open) closeFilters();
  if (open) catalogPanel.scrollIntoView({ behavior: "smooth", block: "start" });
}

function closeFilters() {
  panel.hidden = true;
  filterGiftId = null;
  filterGift = null;
}

function selectedOption(type) {
  const options = type === "backdrop" ? traitOptions.backdrops : traitOptions.patterns;
  return options.find(option => String(option.id) === traitSelection[type]) || null;
}

function updateTraitPreview() {
  const backdrop = selectedOption("backdrop");
  const pattern = selectedOption("pattern");
  const art = document.getElementById("preview-art");
  const patternLayer = document.getElementById("preview-pattern");
  art.style.setProperty("--center", backdrop?.center || "#314536");
  art.style.setProperty("--edge", backdrop?.edge || "#16271d");
  patternLayer.style.backgroundImage = pattern?.image
    ? `url("${pattern.image}"), radial-gradient(circle, #e1f4d0 2px, transparent 3px)`
    : pattern ? "radial-gradient(circle, #e1f4d0 2px, transparent 3px)" : "";
  patternLayer.classList.toggle("has-pattern", !!pattern);
  document.getElementById("preview-backdrop-name").textContent = backdrop?.name || "Любой фон";
  document.getElementById("preview-pattern-name").textContent = pattern?.name || "Любой узор";
  document.getElementById("backdrop-value").textContent = backdrop?.name || "Любой фон";
  document.getElementById("pattern-value").textContent = pattern?.name || "Любой узор";
  art.classList.remove("preview-change");
  void art.offsetWidth;
  art.classList.add("preview-change");
}

function closePicker(fromDrag = false) {
  if (pickerOverlay.hidden || closeTimer) return;
  const returnFocus = pickerType === "backdrop" ? document.getElementById("backdrop-picker") : document.getElementById("pattern-picker");
  if (fromDrag) {
    pickerOverlay.classList.add("is-drag-closing");
    pickerSheet.style.transition = "transform .24s ease-in";
    pickerShade.style.transition = "opacity .24s ease-in";
    pickerSheet.style.transform = "translateY(100%)";
    pickerShade.style.opacity = "0";
  } else {
    pickerSheet.style.animation = "";
    pickerSheet.style.transform = "";
    pickerOverlay.classList.add("is-closing");
  }
  closeTimer = setTimeout(() => {
    pickerOverlay.hidden = true;
    pickerOverlay.classList.remove("is-closing", "is-drag-closing");
    pickerSheet.style.transition = pickerSheet.style.transform = pickerSheet.style.animation = "";
    pickerShade.style.transition = pickerShade.style.opacity = "";
    pickerType = null;
    pickerQuery.value = "";
    document.body.classList.remove("picker-open");
    closeTimer = null;
    returnFocus.focus({ preventScroll: true });
  }, 250);
}

function renderPickerList() {
  if (!pickerType) return;
  const options = pickerType === "backdrop" ? traitOptions.backdrops : traitOptions.patterns;
  const query = pickerQuery.value.trim().toLocaleLowerCase("ru");
  const visible = [{ id: "", name: pickerType === "backdrop" ? "Любой фон" : "Любой узор" }, ...options]
    .filter(option => option.name.toLocaleLowerCase("ru").includes(query));
  pickerList.replaceChildren();
  if (!visible.length) {
    const empty = document.createElement("p");
    empty.className = "picker-empty";
    empty.textContent = "Ничего не найдено";
    pickerList.append(empty);
  }
  for (const [index, option] of visible.entries()) {
    const row = document.createElement("button");
    row.type = "button";
    row.className = "picker-option";
    row.style.animationDelay = `${Math.min(index, 8) * 25}ms`;
    row.setAttribute("aria-pressed", String(traitSelection[pickerType === "backdrop" ? "backdrop" : "pattern"] === String(option.id)));
    const swatch = document.createElement("span");
    swatch.className = pickerType === "backdrop" ? "picker-swatch backdrop-swatch" : "picker-swatch pattern-swatch";
    if (pickerType === "backdrop" && option.center) {
      swatch.style.background = `radial-gradient(circle, ${option.center}, ${option.edge})`;
    } else if (pickerType === "pattern" && option.image?.startsWith("demo/")) {
      swatch.style.backgroundImage = `url("${option.image}")`;
    }
    const name = document.createElement("span");
    name.textContent = option.name;
    const tick = document.createElement("span");
    tick.className = "picker-tick";
    tick.textContent = row.getAttribute("aria-pressed") === "true" ? "✓" : "";
    row.append(swatch, name, tick);
    row.addEventListener("click", () => {
      traitSelection[pickerType === "backdrop" ? "backdrop" : "pattern"] = String(option.id);
      updateTraitPreview();
      closePicker();
      webapp?.HapticFeedback?.selectionChanged();
    });
    pickerList.append(row);
  }
}

function openPicker(type) {
  if (!filterGiftId) return;
  if (closeTimer) { clearTimeout(closeTimer); closeTimer = null; }
  pickerOverlay.classList.remove("is-closing", "is-drag-closing");
  pickerSheet.style.transition = pickerSheet.style.transform = pickerSheet.style.animation = "";
  pickerShade.style.transition = pickerShade.style.opacity = "";
  pickerType = type;
  document.getElementById("picker-title").textContent = type === "backdrop" ? "Выбери фон" : "Выбери узор";
  pickerOverlay.hidden = false;
  document.body.classList.add("picker-open");
  renderPickerList();
  pickerQuery.focus();
}

async function openFilters(gift) {
  if (filterGiftId === gift.id && !panel.hidden) {
    closeFilters();
    render();
    return;
  }
  filterGiftId = gift.id;
  filterGift = gift;
  const row = [...list.querySelectorAll(".gift-item")].find(item => item.dataset.giftId === gift.id);
  if (row) row.append(panel);
  panel.hidden = false;
  document.getElementById("filter-gift-name").textContent = gift.name;
  document.getElementById("preview-image").src = gift.image || "gift-placeholder.svg";
  document.getElementById("filter-save").disabled = true;
  document.getElementById("backdrop-picker").disabled = true;
  document.getElementById("pattern-picker").disabled = true;
  document.getElementById("backdrop-value").textContent = "Загрузка…";
  document.getElementById("pattern-value").textContent = "Загрузка…";
  panel.scrollIntoView({ behavior: "smooth", block: "start" });
  try {
    const options = await api(`/api/attributes?id=${encodeURIComponent(gift.id)}`);
    if (filterGiftId !== gift.id) return;
    traitOptions = options;
    const current = state.filters?.[gift.id] || {};
    document.getElementById("max-ton").value = current.max_ton || "";
    document.getElementById("max-stars").value = current.max_stars || "";
    const currency = ["all", "ton", "stars"].includes(current.currency) ? current.currency : "all";
    panel.querySelector(`input[name="currency"][value="${currency}"]`).checked = true;
    updatePriceAvailability();
    traitSelection = { backdrop: String(current.backdrop_id || ""), pattern: String(current.pattern_id || "") };
    updateTraitPreview();
    document.getElementById("backdrop-picker").disabled = false;
    document.getElementById("pattern-picker").disabled = false;
    document.getElementById("filter-save").disabled = false;
  } catch (error) {
    showNotice(error.message);
    closeFilters();
  }
}

function updatePriceAvailability() {
  const choice = panel.querySelector('input[name="currency"]:checked')?.value || "all";
  document.getElementById("max-ton").disabled = choice === "stars";
  document.getElementById("max-stars").disabled = choice === "ton";
  document.querySelector(".filter-hint").textContent = choice === "all"
    ? "Если заданы оба порога цены, подойдёт лот с TON или Stars ниже соответствующего порога."
    : choice === "ton" ? "Показывать только лоты с ценой в TON." : "Показывать только лоты с ценой в Stars.";
}

async function saveFilters(clear = false) {
  if (!filterGiftId || busy) return;
  const id = filterGiftId;
  const body = { id, max_ton: clear ? "" : document.getElementById("max-ton").value,
    max_stars: clear ? "" : document.getElementById("max-stars").value,
    backdrop_id: clear ? "" : traitSelection.backdrop,
    pattern_id: clear ? "" : traitSelection.pattern,
    currency: clear ? "all" : panel.querySelector('input[name="currency"]:checked')?.value || "all" };
  if ([body.max_ton, body.max_stars].some(v => v && (!Number.isFinite(Number(v)) || Number(v) < 0))) {
    showNotice("Цена должна быть неотрицательным числом");
    return;
  }
  busy = true;
  document.getElementById("filter-save").disabled = true;
  try {
    await api("/api/filter", body);
    if (!state.all && !state.selected.map(String).includes(id)) {
      await api("/api/watch", { mode: "gift", id, enabled: true });
    }
    await refresh();
    closeFilters();
    showNotice(isStaticSite ? "Выбор готов. Нажми «Применить в боте» внизу страницы." :
      clear ? "Фильтры сброшены" : "Фильтры сохранены. Новые подходящие лоты придут в чат.");
  } catch (error) {
    showNotice(error.message);
  } finally {
    busy = false;
    document.getElementById("filter-save").disabled = false;
    render();
  }
}

async function refresh() {
  state = await api("/api/state");
  document.getElementById("live").innerHTML = isStaticSite
    ? '<span class="live-dot"></span>Мини‑апп'
    : isLocalPreview
    ? '<span class="live-dot"></span>Демо'
    : `<span class="live-dot"></span>${state.scanning === false ? "Поиск остановлен" : "Сканирование"}`;
  render();
  if (latestRecentFeed) { lastItemsSignature = ""; renderRecent(latestRecentFeed, lastRecentSource); }
}

const recentFeedUrl = "https://api.github.com/repos/dimkaww19/telegram-gift-market-tracker/issues/1";
const issuePollMs = 75000;
let lastIssueFetch = 0;
let issueLoading = false;
let liveLoading = false;
let liveUrl = null;
let liveFailures = 0;
let lastLiveSuccess = 0;
let lastItemsSignature = "";
let latestRecentFeed = null;
let lastRecentSource = "issue";

async function loadRemoteSettings() {
  if (!isStaticSite || !initData || !liveUrl || !staticState || settingsDirty || remoteSettingsLoaded) return;
  try {
    const response = await fetch(new URL("/api/settings", liveUrl), {
      headers: { Authorization: `tma ${initData}` }, cache: "no-store"
    });
    if (!response.ok) return;
    const saved = await response.json();
    if (settingsDirty) return;
    staticAppliedScanning = saved.scanning !== false;
    staticState = { ...saved, gifts: staticCatalog.gifts || [], listings: staticState.listings };
    remoteSettingsLoaded = true;
    await refresh();
  } catch (_) { /* Keyboard launches may lack signed initData */ }
}

function safeLiveUrl(value) {
  try {
    const url = new URL(value);
    if (url.protocol !== "https:" || !url.hostname.endsWith(".trycloudflare.com")) return null;
    return new URL("/api/recent", url).href;
  } catch (_) { return null; }
}

function setView(view) {
  currentView = view;
  const recent = view === "recent";
  settingsTab.classList.toggle("is-active", !recent);
  settingsTab.setAttribute("aria-pressed", String(!recent));
  recentTab.classList.toggle("is-active", recent);
  recentTab.setAttribute("aria-pressed", String(recent));
  document.querySelector(".intro").hidden = recent;
  document.querySelector(".overview").hidden = recent;
  document.querySelector(".controls").hidden = recent;
  if (recent) closeFilters();
  scanControl.hidden = recent;
  recentSection.hidden = !recent;
  if (isStaticSite) document.getElementById("static-actions").hidden = recent;
  if (recent) {
    document.getElementById("recent-indicator").hidden = true;
    loadLiveRecent();
    loadRecent();
  }
  window.scrollTo({ top: 0, behavior: matchMedia("(prefers-reduced-motion: reduce)").matches ? "auto" : "smooth" });
}

function safeGiftUrl(value) {
  try {
    const url = new URL(value);
    return url.protocol === "https:" && url.hostname === "t.me" && url.pathname.startsWith("/nft/") ? url.href : null;
  } catch (_) { return null; }
}

function dateLabel(value) {
  const date = typeof value === "number" ? new Date(value * 1000) : new Date(value);
  if (Number.isNaN(date.getTime())) return "Недавно";
  return new Intl.DateTimeFormat("ru-RU", { day: "numeric", month: "short", hour: "2-digit", minute: "2-digit" }).format(date);
}

function renderRecent(feed, source = "issue") {
  lastRecentSource = source;
  const items = Array.isArray(feed.items) ? feed.items : [];
  if (Number.isSafeInteger(feed.listings) && feed.listings >= 0) {
    if (state) state.listings = feed.listings;
    if (staticState) staticState.listings = feed.listings;
    document.getElementById("seen-count").textContent = new Intl.NumberFormat("ru-RU").format(feed.listings);
  }
  document.getElementById("recent-updated").textContent = source === "live"
    ? `Связь с ботом · ${dateLabel(new Date().toISOString())}`
    : feed.published_at || feed.updated_at
      ? `Обновлено · ${dateLabel(feed.published_at || feed.updated_at)}` : "Ожидаем новые лоты";
  const signature = JSON.stringify(items.map(item => item.slug));
  if (lastItemsSignature && signature !== lastItemsSignature && currentView !== "recent") {
    document.getElementById("recent-indicator").hidden = false;
  }
  if (signature === lastItemsSignature) return;
  lastItemsSignature = signature;
  recentList.replaceChildren();
  if (!items.length) {
    const empty = document.createElement("p");
    empty.className = "recent-empty";
    empty.textContent = "Новых объявлений после запуска сканера пока нет. Здесь появятся лоты из отслеживаемых ботом коллекций.";
    recentList.append(empty);
    return;
  }
  const images = new Map((state?.gifts || staticCatalog?.gifts || []).map(gift => [String(gift.id), gift.image]));
  for (const item of items.slice(0, 40)) {
    const href = safeGiftUrl(item.url);
    if (!href) continue;
    const card = document.createElement("article");
    card.className = "recent-card";
    const image = document.createElement("img");
    image.className = "recent-image";
    image.src = images.get(String(item.gift_id)) || "gift-placeholder.svg";
    image.alt = "";
    image.loading = "lazy";
    image.onerror = () => { image.onerror = null; image.src = "gift-placeholder.svg"; };
    const copy = document.createElement("div");
    copy.className = "recent-copy";
    const title = document.createElement("a");
    title.href = href;
    title.target = "_blank";
    title.rel = "noopener noreferrer";
    title.textContent = `${item.title || "Подарок"}${item.num ? ` #${item.num}` : ""} ↗`;
    title.addEventListener("click", event => {
      if (webapp?.openTelegramLink) {
        event.preventDefault();
        webapp.openTelegramLink(href);
      }
    });
    const details = document.createElement("p");
    details.textContent = `${item.seller || "Продавец скрыт"} · ${dateLabel(item.seen_at)}`;
    copy.append(title, details);
    const price = document.createElement("strong");
    price.className = "recent-price";
    price.textContent = item.price || "Цена не указана";
    card.append(image, copy, price);
    recentList.append(card);
  }
  if (!recentList.children.length) recentList.textContent = "Недавние лоты пока недоступны.";
}

async function loadRecent(force = false) {
  if (!isStaticSite && !isLocalPreview) return loadLocalRecent();
  if (issueLoading || Date.now() - lastIssueFetch < (force ? 15000 : issuePollMs)) return;
  issueLoading = true;
  lastIssueFetch = Date.now();
  recentRefresh.disabled = true;
  try {
    const response = await fetch(`${recentFeedUrl}?t=${Date.now()}`, { cache: "no-store" });
    if (!response.ok) throw new Error("Источник временно недоступен");
    const issue = await response.json();
    const issueFeed = JSON.parse(issue.body || "{}");
    liveUrl = safeLiveUrl(issueFeed.live_url);
    loadRemoteSettings();
    const issueTime = Date.parse(issueFeed.published_at || issueFeed.updated_at || "");
    const currentTime = Date.parse(latestRecentFeed?.published_at || latestRecentFeed?.updated_at || "");
    if (Date.now() - lastLiveSuccess > 15000 && !(issueTime < currentTime)) {
      latestRecentFeed = issueFeed;
      renderRecent(issueFeed);
    }
    if (liveUrl) loadLiveRecent();
  } catch (_) {
    if (Date.now() - lastLiveSuccess > 15000) {
      if (!recentList.querySelector(".recent-card")) {
        recentList.innerHTML = '<p class="recent-empty">Недавние лоты сейчас недоступны. Попробуй открыть раздел чуть позже.</p>';
      }
      document.getElementById("recent-updated").textContent = "Нет связи с лентой";
    }
  } finally {
    issueLoading = false;
    recentRefresh.disabled = false;
  }
}

async function loadLiveRecent() {
  if (!liveUrl || liveLoading || document.hidden) return;
  liveLoading = true;
  try {
    const response = await fetch(`${liveUrl}?t=${Date.now()}`, { cache: "no-store", credentials: "omit" });
    if (!response.ok) throw new Error("Прямое соединение недоступно");
    latestRecentFeed = await response.json();
    renderRecent(latestRecentFeed, "live");
    lastLiveSuccess = Date.now();
    liveFailures = 0;
  } catch (_) {
    if (++liveFailures >= 3) {
      liveUrl = null;
      document.getElementById("recent-updated").textContent = "Прямой эфир недоступен · данные из ленты";
    }
  } finally {
    liveLoading = false;
  }
}

let localRecentLoading = false;
async function loadLocalRecent() {
  if (localRecentLoading || !initData || document.hidden) return;
  localRecentLoading = true;
  try {
    latestRecentFeed = await api("/api/recent");
    renderRecent(latestRecentFeed, "live");
  } catch (_) {
    document.getElementById("recent-updated").textContent = "Нет связи с ботом";
  } finally { localRecentLoading = false; }
}

loadRecent();
setInterval(() => { if (!document.hidden) loadRecent(); }, issuePollMs);
setInterval(() => { if (!document.hidden) loadLiveRecent(); }, 6000);
setInterval(() => { if (!document.hidden && !isStaticSite && !isLocalPreview) loadLocalRecent(); }, 5000);
document.addEventListener("visibilitychange", () => {
  if (!document.hidden) { loadRecent(); loadLiveRecent(); }
});

async function change(body) {
  if (busy) return;
  busy = true;
  showNotice("");
  render();
  try {
    await api("/api/watch", body);
    await refresh();
    if (isStaticSite && body.mode === "scanning") {
      showNotice("Режим поиска выбран. Нажми «Применить в боте», чтобы он заработал.");
    }
    webapp?.HapticFeedback?.selectionChanged();
  } catch (error) {
    showNotice(error.message);
    all.checked = !!state?.all;
  } finally {
    busy = false;
    render();
  }
}

all.addEventListener("change", () => change({ mode: "all", enabled: all.checked }));
scanToggle.addEventListener("click", () => change({ mode: "scanning", enabled: state?.scanning === false }));
settingsTab.addEventListener("click", () => setView("settings"));
recentTab.addEventListener("click", () => setView("recent"));
recentRefresh.addEventListener("click", () => {
  if (!isStaticSite && !isLocalPreview) loadLocalRecent();
  else if (liveUrl) loadLiveRecent();
  else loadRecent(true);
});
globalCurrency.addEventListener("change", event => {
  if (event.target.name === "all-currency") change({ mode: "all_currency", currency: event.target.value });
});
async function saveGlobalLimits() {
  try {
    const limits = readGlobalLimits();
    await api("/api/watch", { mode: "all_limits", ...limits });
    state.all_min_ton = limits.min_ton;
    state.all_min_stars = limits.min_stars;
    state.all_max_ton = limits.max_ton;
    state.all_max_stars = limits.max_stars;
    showNotice(isStaticSite ? "Предел цены готов. Нажми «Применить в боте», чтобы сохранить его." : "Предел цены сохранён.");
  } catch (error) {
    showNotice(error.message);
  }
}
globalMinTon.addEventListener("change", saveGlobalLimits);
globalMinStars.addEventListener("change", saveGlobalLimits);
globalMaxTon.addEventListener("change", saveGlobalLimits);
globalMaxStars.addEventListener("change", saveGlobalLimits);
for (const input of [globalMinTon, globalMaxTon, globalMinStars, globalMaxStars]) {
  input.addEventListener("input", () => { if (isStaticSite) settingsDirty = true; });
}
openCatalogButton.addEventListener("click", () => setCatalogOpen(!catalogOpen));
document.getElementById("close-catalog").addEventListener("click", () => setCatalogOpen(false));
search.addEventListener("input", () => { closeFilters(); render(); });
sort.addEventListener("change", render);
document.getElementById("filter-close").addEventListener("click", () => { closeFilters(); render(); });
panel.querySelectorAll('input[name="currency"]').forEach(input => input.addEventListener("change", updatePriceAvailability));
document.getElementById("filter-save").addEventListener("click", () => saveFilters());
document.getElementById("filter-clear").addEventListener("click", () => saveFilters(true));
document.getElementById("backdrop-picker").addEventListener("click", () => openPicker("backdrop"));
document.getElementById("pattern-picker").addEventListener("click", () => openPicker("pattern"));
document.getElementById("static-apply").addEventListener("click", async () => {
  if (!isStaticSite) return;
  if (!initData && (!webapp?.sendData || !new URLSearchParams(location.search).has("state"))) {
    showNotice("Открой мини‑апп через кнопку в чате с ботом, чтобы применить настройки.");
    return;
  }
  try {
    const limits = readGlobalLimits();
    staticState.all_min_ton = limits.min_ton;
    staticState.all_min_stars = limits.min_stars;
    staticState.all_max_ton = limits.max_ton;
    staticState.all_max_stars = limits.max_stars;
  } catch (error) {
    showNotice(error.message);
    return;
  }
  const filters = Object.fromEntries(Object.entries(staticState.filters).filter(([, values]) =>
    values && (values.max_ton || values.max_stars || values.backdrop_id || values.pattern_id ||
      (values.currency && values.currency !== "all"))));
  const payload = JSON.stringify({ v: 1, all: staticState.all, scanning: staticState.scanning !== false,
    all_currency: staticState.all_currency || "all",
    all_min_ton: staticState.all_min_ton || "",
    all_min_stars: staticState.all_min_stars || "",
    all_max_ton: staticState.all_max_ton || "", all_max_stars: staticState.all_max_stars || "",
    selected: staticState.selected.map(String), filters });
  if (new TextEncoder().encode(payload).length > 4096) {
    showNotice("Слишком много фильтров для одной отправки. Уменьши их число и попробуй снова.");
    return;
  }
  if (initData && liveUrl) {
    showNotice("Сохраняем настройки в боте…");
    try {
      const response = await fetch(new URL("/api/apply", liveUrl), {
        method: "POST", headers: { Authorization: `tma ${initData}`, "Content-Type": "application/json" },
        body: payload, cache: "no-store"
      });
      const result = await response.json();
      if (!response.ok) throw new Error(result.error || "Не удалось сохранить настройки");
      staticAppliedScanning = result.scanning !== false;
      settingsDirty = false;
      remoteSettingsLoaded = true;
      staticState = { ...result, gifts: staticCatalog.gifts || [], listings: staticState.listings };
      await refresh();
      showNotice("✅ Настройки сохранены в боте.");
      return;
    } catch (error) {
      showNotice(`Не удалось сохранить настройки: ${error.message}`);
      return;
    }
  }
  if (initData) {
    showNotice("Нет связи с ботом. Настройки не сохранены, попробуй снова позже.");
    return;
  }
  if (!webapp?.sendData || !new URLSearchParams(location.search).has("state")) {
    showNotice("Нет связи с ботом. Попробуй снова позже.");
    return;
  }
  showNotice("Отправляем настройки боту. Дождись подтверждения в чате…");
  try { webapp.sendData(payload); }
  catch (error) { showNotice(`Не удалось отправить настройки: ${error.message}`); }
});
document.getElementById("picker-close").addEventListener("click", () => closePicker());
document.querySelector(".picker-shade").addEventListener("click", () => closePicker());
pickerQuery.addEventListener("input", renderPickerList);
let skipGripClick = false;
pickerGrip.addEventListener("pointerdown", event => {
  if (event.button !== 0 || closeTimer) return;
  gripStartY = event.clientY;
  gripDistance = 0;
  skipGripClick = false;
  pickerGrip.setPointerCapture(event.pointerId);
  pickerSheet.style.animation = "none";
});
pickerGrip.addEventListener("pointermove", event => {
  if (gripStartY === null) return;
  gripDistance = Math.max(0, event.clientY - gripStartY);
  pickerSheet.style.transform = `translateY(${gripDistance}px)`;
  pickerShade.style.opacity = String(Math.max(.2, 1 - gripDistance / 350));
});
pickerGrip.addEventListener("pointerup", () => {
  if (gripStartY === null) return;
  gripStartY = null;
  skipGripClick = gripDistance > 8;
  if (gripDistance > 85) closePicker(true);
  else {
    pickerSheet.style.transition = "transform .28s cubic-bezier(.2,.8,.2,1)";
    pickerSheet.style.transform = "translateY(0)";
    pickerShade.style.transition = "opacity .28s ease";
    pickerShade.style.opacity = "1";
  }
});
pickerGrip.addEventListener("pointercancel", () => {
  gripStartY = null;
  pickerSheet.style.transform = "translateY(0)";
  pickerShade.style.opacity = "1";
});
pickerGrip.addEventListener("click", () => {
  if (skipGripClick) { skipGripClick = false; return; }
  closePicker();
});
document.addEventListener("keydown", event => {
  if (event.key !== "Escape") return;
  if (!pickerOverlay.hidden) closePicker();
  else if (!themeMenu.hidden) closeThemeMenu();
});
if (isStaticSite) {
  document.getElementById("static-actions").hidden = false;
  fetch("catalog.json", { cache: "no-store" }).then(response => {
    if (!response.ok) throw new Error("Каталог подарков не загрузился");
    return response.json();
  }).then(catalog => {
    staticCatalog = catalog;
    let saved = {};
    try {
      const encoded = new URLSearchParams(location.search).get("state") || "";
      if (encoded) saved = JSON.parse(atob(encoded.replace(/-/g, "+").replace(/_/g, "/")));
    } catch (_) { /* Opened without a state snapshot */ }
    staticAppliedScanning = saved.scanning !== false;
    staticState = { all: !!saved.all, scanning: staticAppliedScanning,
      all_currency: ["all", "ton", "stars"].includes(saved.all_currency) ? saved.all_currency : "all",
      all_min_ton: String(saved.all_min_ton || "7"),
      all_min_stars: String(saved.all_min_stars || "125"),
      all_max_ton: String(saved.all_max_ton || ""), all_max_stars: String(saved.all_max_stars || ""),
      selected: Array.isArray(saved.selected) ? saved.selected.map(String) : [],
      filters: saved.filters && typeof saved.filters === "object" ? saved.filters : {},
      gifts: catalog.gifts || [], listings: 0 };
    showNotice(webapp ? "Выбирай подарки и фильтры, затем нажми «Применить в боте»." :
      "Это просмотр сайта. Чтобы сохранить настройки, открой мини‑апп кнопкой в чате с ботом.");
    loadRemoteSettings();
    return refresh();
  }).catch(error => showNotice(error.message));
} else if (isLocalPreview) {
  showNotice("Демонстрация с примерными подарками. Настройки здесь не влияют на бота.");
  document.querySelector("footer").firstChild.textContent = "ДЕМО · БЕЗ TELEGRAM ";
  refresh().then(async () => {
    if (["#filters", "#backdrops", "#patterns"].includes(location.hash)) {
      await openFilters(previewState.gifts[0]);
      if (location.hash === "#backdrops") openPicker("backdrop");
      if (location.hash === "#patterns") openPicker("pattern");
    }
  }).catch(error => showNotice(error.message));
} else if (!initData) {
  document.getElementById("live").classList.add("offline");
  document.getElementById("live").textContent = "Нет доступа";
  showNotice("Открой мини‑апп через кнопку «Маркет» в чате со своим Telegram‑ботом.");
  list.innerHTML = '<p class="empty">Данные доступны только владельцу бота</p>';
  all.disabled = true;
  globalCurrency.querySelectorAll("input").forEach(input => { input.disabled = true; });
} else {
  refresh().catch(error => {
    document.getElementById("live").classList.add("offline");
    document.getElementById("live").textContent = "Нет связи";
    showNotice(error.message);
  });
}
