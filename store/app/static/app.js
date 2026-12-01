"use strict";

const state = {
  products: [],
  category: null,
  query: "",
  cart: loadCart(), // { sku: quantity }
  discount: "",
};

const $ = (id) => document.getElementById(id);
const rupees = (paise) => "₹" + (paise / 100).toLocaleString("en-IN", { minimumFractionDigits: paise % 100 ? 2 : 0, maximumFractionDigits: 2 });

function loadCart() {
  try { return JSON.parse(localStorage.getItem("freshcart.cart")) || {}; } catch { return {}; }
}
function saveCart() {
  try { localStorage.setItem("freshcart.cart", JSON.stringify(state.cart)); } catch { /* private mode */ }
}

async function api(path, options = {}) {
  const res = await fetch(path, {
    headers: { "Content-Type": "application/json" },
    ...options,
  });
  const body = await res.json().catch(() => ({}));
  if (!res.ok) {
    const err = new Error(formatDetail(body.detail) || `Request failed (${res.status})`);
    err.status = res.status;
    err.traceId = body.trace_id;
    throw err;
  }
  return body;
}

function formatDetail(detail) {
  if (!detail) return "";
  if (typeof detail === "string") return detail;
  if (Array.isArray(detail)) return detail.map((d) => (typeof d === "string" ? d : d.msg)).join("; ");
  return JSON.stringify(detail);
}

function toast(message, traceId) {
  const el = $("toast");
  el.textContent = message;
  if (traceId) {
    const code = document.createElement("code");
    code.textContent = ` trace ${traceId.slice(0, 16)}…`;
    el.append(code);
  }
  el.hidden = false;
  clearTimeout(toast.timer);
  toast.timer = setTimeout(() => { el.hidden = true; }, 6000);
}

// ------------------------------------------------------------------ catalogue

async function loadCategories() {
  const categories = await api("/api/categories");
  const nav = $("categories");
  nav.replaceChildren();
  for (const name of [null, ...categories]) {
    const chip = document.createElement("button");
    chip.type = "button";
    chip.className = "chip";
    chip.textContent = name || "All";
    chip.setAttribute("aria-pressed", String(state.category === name));
    chip.addEventListener("click", () => {
      state.category = name;
      for (const c of nav.children) c.setAttribute("aria-pressed", String(c === chip));
      loadProducts();
    });
    nav.append(chip);
  }
}

async function loadProducts() {
  const params = new URLSearchParams();
  if (state.query) params.set("q", state.query);
  if (state.category) params.set("category", state.category);
  try {
    state.products = await api(`/api/products?${params}`);
    $("status").textContent = state.products.length ? "" : `No groceries match “${state.query}”.`;
    renderProducts();
  } catch (err) {
    $("status").textContent = "Couldn't load products.";
    toast(err.message, err.traceId);
  }
}

function renderProducts() {
  const grid = $("products");
  grid.replaceChildren();
  for (const p of state.products) {
    const card = document.createElement("article");
    card.className = "card";

    const emoji = document.createElement("div");
    emoji.className = "card-emoji";
    emoji.textContent = p.emoji;

    const name = document.createElement("div");
    name.className = "card-name";
    name.textContent = p.name;

    const unit = document.createElement("div");
    unit.className = "card-unit";
    unit.textContent = p.unit;

    const stock = document.createElement("div");
    stock.className = "card-stock";
    stock.textContent = p.stock <= 0 ? "Out of stock" : p.stock < 20 ? `Only ${p.stock} left` : "";

    const foot = document.createElement("div");
    foot.className = "card-foot";
    const price = document.createElement("span");
    price.className = "price";
    price.textContent = rupees(p.price_paise);
    foot.append(price, quantityControl(p));

    card.append(emoji, name, unit, stock, foot);
    grid.append(card);
  }
}

function quantityControl(p) {
  const qty = state.cart[p.sku] || 0;
  if (!qty) {
    const add = document.createElement("button");
    add.type = "button";
    add.className = "add";
    add.textContent = "Add";
    add.disabled = p.stock <= 0;
    add.addEventListener("click", () => setQty(p.sku, 1));
    return add;
  }
  return stepper(p.sku, qty);
}

function stepper(sku, qty) {
  const wrap = document.createElement("div");
  wrap.className = "stepper";
  const minus = document.createElement("button");
  minus.type = "button";
  minus.textContent = "−";
  minus.setAttribute("aria-label", "Remove one");
  minus.addEventListener("click", () => setQty(sku, qty - 1));
  const count = document.createElement("span");
  count.textContent = qty;
  const plus = document.createElement("button");
  plus.type = "button";
  plus.textContent = "+";
  plus.setAttribute("aria-label", "Add one");
  plus.addEventListener("click", () => setQty(sku, qty + 1));
  wrap.append(minus, count, plus);
  return wrap;
}

// ------------------------------------------------------------------ cart

function setQty(sku, qty) {
  if (qty <= 0) delete state.cart[sku];
  else state.cart[sku] = qty;
  saveCart();
  renderProducts();
  renderCart();
}

function cartItems() {
  return Object.entries(state.cart).map(([sku, quantity]) => ({ sku, quantity }));
}

function productBySku(sku) {
  return state.allProducts?.find((p) => p.sku === sku) || state.products.find((p) => p.sku === sku);
}

async function renderCart() {
  const items = cartItems();
  $("cart-count").textContent = items.reduce((n, i) => n + i.quantity, 0);
  $("cart-empty").hidden = items.length > 0;
  $("cart-footer").hidden = items.length === 0;

  const list = $("cart-lines");
  list.replaceChildren();
  for (const { sku, quantity } of items) {
    const p = productBySku(sku);
    if (!p) continue;
    const li = document.createElement("li");
    li.className = "cart-line";
    const emoji = document.createElement("span");
    emoji.className = "emoji";
    emoji.textContent = p.emoji;
    const meta = document.createElement("div");
    meta.className = "meta";
    meta.textContent = p.name;
    const small = document.createElement("small");
    small.textContent = `${p.unit} · ${rupees(p.price_paise * quantity)}`;
    meta.append(small);
    li.append(emoji, meta, stepper(sku, quantity));
    list.append(li);
  }
  if (items.length) await refreshQuote();
}

async function refreshQuote() {
  const items = cartItems();
  $("quote-error").textContent = "";
  try {
    const q = await api("/api/cart/quote", {
      method: "POST",
      body: JSON.stringify({ items, discount_code: state.discount || null }),
    });
    renderBreakdown(q);
    $("checkout").disabled = false;
  } catch (err) {
    $("quote-error").textContent = err.message;
    if (err.status === 422 && state.discount) {
      state.discount = "";
      return refreshQuote();
    }
  }
}

function renderBreakdown(q) {
  const rows = [
    ["Items", rupees(q.subtotal)],
    ...(q.discount ? [[`Discount (${q.discount_code})`, "−" + rupees(q.discount)]] : []),
    ["Delivery", q.delivery_fee ? rupees(q.delivery_fee) : "Free"],
    ["GST (5%)", rupees(q.gst)],
  ];
  const dl = $("breakdown");
  dl.replaceChildren();
  for (const [label, value] of rows) {
    const dt = document.createElement("dt");
    dt.textContent = label;
    const dd = document.createElement("dd");
    dd.textContent = value;
    dl.append(dt, dd);
  }
  const dt = document.createElement("dt");
  dt.className = "total";
  dt.textContent = "To pay";
  const dd = document.createElement("dd");
  dd.className = "total";
  dd.textContent = rupees(q.total);
  dl.append(dt, dd);
}

async function checkout() {
  const name = $("customer").value.trim();
  if (!name) { $("quote-error").textContent = "Please enter your name."; $("customer").focus(); return; }
  const button = $("checkout");
  button.disabled = true;
  button.textContent = "Placing order…";
  try {
    const order = await api("/api/checkout", {
      method: "POST",
      body: JSON.stringify({ items: cartItems(), discount_code: state.discount || null, customer_name: name }),
    });
    state.cart = {};
    state.discount = "";
    $("discount").value = "";
    saveCart();
    closeCart();
    $("confirmation-text").textContent = `Thanks ${order.customer_name}! Order #${order.id} for ${rupees(order.total)} is on its way.`;
    $("confirmation").showModal();
    await refreshAll();
  } catch (err) {
    $("quote-error").textContent = err.message;
    toast(err.status >= 500 ? "Checkout failed — our team has been alerted." : err.message, err.traceId);
  } finally {
    button.disabled = false;
    button.textContent = "Place order";
  }
}

// ------------------------------------------------------------------ drawer

function openCart() {
  $("cart").classList.add("open");
  $("cart").setAttribute("aria-hidden", "false");
  $("scrim").hidden = false;
  renderCart();
}
function closeCart() {
  $("cart").classList.remove("open");
  $("cart").setAttribute("aria-hidden", "true");
  $("scrim").hidden = true;
}

async function refreshAll() {
  state.allProducts = await api("/api/products");
  await loadProducts();
  renderCart();
}

function debounce(fn, ms) {
  let t;
  return (...args) => { clearTimeout(t); t = setTimeout(() => fn(...args), ms); };
}

document.addEventListener("DOMContentLoaded", async () => {
  $("search").addEventListener("input", debounce((e) => { state.query = e.target.value.trim(); loadProducts(); }, 250));
  $("cart-button").addEventListener("click", openCart);
  $("cart-close").addEventListener("click", closeCart);
  $("scrim").addEventListener("click", closeCart);
  $("apply-discount").addEventListener("click", () => { state.discount = $("discount").value.trim(); refreshQuote(); });
  $("checkout").addEventListener("click", checkout);
  $("confirmation-close").addEventListener("click", () => $("confirmation").close());
  try {
    await loadCategories();
    await refreshAll();
  } catch (err) {
    toast("The store is waking up — refresh in a few seconds.", err.traceId);
  }
});
