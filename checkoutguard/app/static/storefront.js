/* CheckoutGuard Storefront client actions.
 * Security rules:
 * 1. Never use innerHTML; render all dynamic text exclusively via textContent.
 * 2. Read CSRF cookie and send X-CSRF-Token on all unsafe /api/v1/* requests.
 * 3. Validate ?next= redirects strictly to same-origin paths starting with "/" and not "//".
 * 4. Format INR minor units with BigInt integer arithmetic (zero floats).
 */
(function () {
  "use strict";

  const body = document.body;
  const csrfCookieName = body.dataset.csrfCookie || "cg_csrf";
  const csrfHeaderName = body.dataset.csrfHeader || "X-CSRF-Token";
  const isAuthenticated = body.dataset.authenticated === "true";

  function readCookie(name) {
    const prefix = name + "=";
    const parts = document.cookie ? document.cookie.split(";") : [];
    for (const raw of parts) {
      const trimmed = raw.trim();
      if (trimmed.startsWith(prefix)) {
        return decodeURIComponent(trimmed.slice(prefix.length));
      }
    }
    return "";
  }

  function sanitizeNextPath(candidate) {
    if (typeof candidate !== "string") {
      return "/";
    }
    const trimmed = candidate.trim();
    if (!trimmed || !trimmed.startsWith("/") || trimmed.startsWith("//")) {
      return "/";
    }
    if (trimmed.includes("\\") || /[\r\n\t]/.test(trimmed)) {
      return "/";
    }
    return trimmed;
  }

  function generateIdempotencyKey() {
    if (window.crypto && typeof window.crypto.randomUUID === "function") {
      return window.crypto.randomUUID();
    }
    const bytes = new Uint8Array(16);
    window.crypto.getRandomValues(bytes);
    return Array.from(bytes, (b) => b.toString(16).padStart(2, "0")).join("");
  }

  function formatInrMinor(minorInt) {
    const val = BigInt(minorInt);
    const neg = val < 0n;
    const abs = neg ? -val : val;
    const rupees = (abs / 100n).toString().replace(/\B(?=(\d{3})+(?!\d))/g, ",");
    const paise = (abs % 100n).toString().padStart(2, "0");
    return (neg ? "-₹" : "₹") + rupees + "." + paise;
  }

  function showBanner(el, message, isError) {
    if (!el) {
      return;
    }
    el.textContent = message;
    el.classList.remove("hidden", "alert-error", "alert-ok");
    el.classList.add(isError ? "alert-error" : "alert-ok");
  }

  function hideBanner(el) {
    if (!el) {
      return;
    }
    el.textContent = "";
    el.classList.add("hidden");
  }

  function extractErrorMessage(data, fallback) {
    if (data && data.error && typeof data.error.message === "string") {
      return data.error.message;
    }
    return fallback;
  }

  async function apiRequest(path, options) {
    const method = (options && options.method) || "GET";
    const headers = Object.assign({ Accept: "application/json" }, (options && options.headers) || {});
    if (["POST", "PUT", "PATCH", "DELETE"].includes(method.toUpperCase())) {
      const csrf = readCookie(csrfCookieName);
      if (csrf) {
        headers[csrfHeaderName] = csrf;
      }
    }
    let reqBody = undefined;
    if (options && options.json !== undefined) {
      headers["Content-Type"] = "application/json";
      reqBody = JSON.stringify(options.json);
    }
    const response = await fetch(path, {
      method: method,
      headers: headers,
      body: reqBody,
      credentials: "same-origin",
    });
    let payload = null;
    if (response.status !== 204) {
      try {
        payload = await response.json();
      } catch (_err) {
        payload = null;
      }
    }
    return { response: response, data: payload };
  }

  // Logout button
  const logoutBtn = document.getElementById("logout-btn");
  if (logoutBtn) {
    logoutBtn.addEventListener("click", async function () {
      logoutBtn.disabled = true;
      await apiRequest("/api/v1/auth/logout", { method: "POST" });
      window.location.assign("/login");
    });
  }

  // Login form
  const loginForm = document.getElementById("login-form");
  if (loginForm) {
    loginForm.addEventListener("submit", async function (ev) {
      ev.preventDefault();
      const errEl = document.getElementById("auth-error");
      hideBanner(errEl);
      const email = document.getElementById("login-email").value;
      const password = document.getElementById("login-password").value;
      const res = await apiRequest("/api/v1/auth/login", {
        method: "POST",
        json: { email: email, password: password },
      });
      if (res.response.ok) {
        window.location.assign(sanitizeNextPath(loginForm.dataset.next));
      } else {
        showBanner(errEl, extractErrorMessage(res.data, "Unable to log in."), true);
      }
    });
  }

  // Register form
  const registerForm = document.getElementById("register-form");
  if (registerForm) {
    registerForm.addEventListener("submit", async function (ev) {
      ev.preventDefault();
      const errEl = document.getElementById("auth-error");
      hideBanner(errEl);
      const fullName = document.getElementById("register-name").value;
      const email = document.getElementById("register-email").value;
      const password = document.getElementById("register-password").value;
      const res = await apiRequest("/api/v1/auth/register", {
        method: "POST",
        json: { full_name: fullName, email: email, password: password },
      });
      if (res.response.ok) {
        window.location.assign(sanitizeNextPath(registerForm.dataset.next));
      } else {
        showBanner(errEl, extractErrorMessage(res.data, "Unable to register account."), true);
      }
    });
  }

  async function addItemToCart(productId, quantity) {
    if (!isAuthenticated) {
      const next = sanitizeNextPath(window.location.pathname + window.location.search);
      window.location.assign("/login?next=" + encodeURIComponent(next));
      return;
    }
    const flash = document.getElementById("flash-alert");
    hideBanner(flash);
    const res = await apiRequest("/api/v1/cart/items", {
      method: "POST",
      json: { product_id: Number(productId), quantity: Number(quantity) },
    });
    if (res.response.ok && res.data) {
      const badge = document.querySelector('[data-testid="nav-cart-count"]');
      if (badge) {
        badge.textContent = String(res.data.item_count);
      }
      showBanner(flash, "Added to cart (" + res.data.item_count + " item(s) in cart).", false);
    } else if (res.response.status === 401) {
      window.location.assign("/login");
    } else {
      showBanner(flash, extractErrorMessage(res.data, "Could not add item to cart."), true);
    }
  }

  // Quick-add buttons on catalogue grid
  for (const btn of document.querySelectorAll(".js-quick-add")) {
    btn.addEventListener("click", function () {
      addItemToCart(btn.dataset.productId, 1);
    });
  }

  // Product detail add form
  const detailAddForm = document.getElementById("detail-add-form");
  if (detailAddForm) {
    detailAddForm.addEventListener("submit", function (ev) {
      ev.preventDefault();
      const qty = document.getElementById("qty-input").value;
      addItemToCart(detailAddForm.dataset.productId, qty);
    });
  }

  // Cart item update / remove / clear
  for (const btn of document.querySelectorAll(".js-update-qty")) {
    btn.addEventListener("click", async function () {
      const flash = document.getElementById("flash-alert");
      const sku = btn.dataset.sku;
      const input = document.querySelector('[data-testid="cart-qty-' + sku + '"]');
      const qty = input ? Number(input.value) : 1;
      const res = await apiRequest("/api/v1/cart/items/" + btn.dataset.productId, {
        method: "PATCH",
        json: { quantity: qty },
      });
      if (res.response.ok) {
        window.location.reload();
      } else {
        showBanner(flash, extractErrorMessage(res.data, "Could not update quantity."), true);
      }
    });
  }

  for (const btn of document.querySelectorAll(".js-remove-item")) {
    btn.addEventListener("click", async function () {
      const flash = document.getElementById("flash-alert");
      const res = await apiRequest("/api/v1/cart/items/" + btn.dataset.productId, {
        method: "DELETE",
      });
      if (res.response.ok) {
        window.location.reload();
      } else {
        showBanner(flash, extractErrorMessage(res.data, "Could not remove item."), true);
      }
    });
  }

  const clearCartBtn = document.getElementById("clear-cart-btn");
  if (clearCartBtn) {
    clearCartBtn.addEventListener("click", async function () {
      const flash = document.getElementById("flash-alert");
      const res = await apiRequest("/api/v1/cart", { method: "DELETE" });
      if (res.response.ok) {
        window.location.reload();
      } else {
        showBanner(flash, extractErrorMessage(res.data, "Could not clear cart."), true);
      }
    });
  }

  // Coupon preview on /cart
  const couponForm = document.getElementById("coupon-preview-form");
  if (couponForm) {
    couponForm.addEventListener("submit", async function (ev) {
      ev.preventDefault();
      const feedback = document.getElementById("coupon-feedback");
      const codeInput = document.getElementById("coupon-input");
      const proceedLink = document.getElementById("proceed-to-checkout-link");
      const code = codeInput.value.trim();
      if (!code) {
        return;
      }
      const res = await apiRequest("/api/v1/cart/coupon/preview", {
        method: "POST",
        json: { code: code },
      });
      feedback.classList.remove("hidden");
      if (res.response.ok && res.data) {
        feedback.textContent =
          "Coupon " +
          res.data.code +
          " saves " +
          formatInrMinor(res.data.discount_minor) +
          " (discounted subtotal: " +
          formatInrMinor(res.data.discounted_subtotal_minor) +
          ").";
        feedback.className = "small stock-ok";
        if (proceedLink) {
          proceedLink.setAttribute("href", "/checkout?coupon=" + encodeURIComponent(res.data.code));
        }
      } else {
        feedback.textContent = extractErrorMessage(res.data, "Invalid coupon.");
        feedback.className = "small stock-out";
        if (proceedLink) {
          proceedLink.setAttribute("href", "/checkout");
        }
      }
    });
  }

  // Checkout submission with per-submission Idempotency-Key
  const checkoutForm = document.getElementById("checkout-form");
  if (checkoutForm) {
    const idemInput = document.getElementById("idempotency-key");
    let usedKeyOnAttempt = false;

    // Rotate Idempotency-Key when user edits payload fields after a prior attempt
    for (const field of checkoutForm.querySelectorAll("input:not(#idempotency-key), select")) {
      field.addEventListener("input", function () {
        if (usedKeyOnAttempt && idemInput) {
          idemInput.value = generateIdempotencyKey();
          usedKeyOnAttempt = false;
        }
      });
    }

    checkoutForm.addEventListener("submit", async function (ev) {
      ev.preventDefault();
      const errEl = document.getElementById("checkout-error");
      const submitBtn = checkoutForm.querySelector('[data-testid="place-order-btn"]');
      hideBanner(errEl);

      if (idemInput && !idemInput.value) {
        idemInput.value = generateIdempotencyKey();
      }
      const idemKey = idemInput ? idemInput.value : generateIdempotencyKey();
      usedKeyOnAttempt = true;

      const couponRaw = document.getElementById("checkout-coupon").value.trim();
      const payload = {
        shipping_address: {
          full_name: document.getElementById("shipping-full-name").value,
          line1: document.getElementById("shipping-line1").value,
          city: document.getElementById("shipping-city").value,
          state: document.getElementById("shipping-state").value,
          postal_code: document.getElementById("shipping-postal-code").value,
          country: document.getElementById("shipping-country").value,
        },
        coupon_code: couponRaw || null,
        payment_token: document.getElementById("payment-token-select").value,
      };

      if (submitBtn) {
        submitBtn.disabled = true;
      }
      const res = await apiRequest("/api/v1/checkout", {
        method: "POST",
        headers: { "Idempotency-Key": idemKey },
        json: payload,
      });
      if (submitBtn) {
        submitBtn.disabled = false;
      }

      if (res.response.ok && res.data && res.data.id) {
        window.location.assign("/orders/" + res.data.id);
        return;
      }

      // Keep the SAME Idempotency-Key on 504 timeout so retry exercises idempotent recovery;
      // rotate on terminal 402/409/422 so the customer can submit a fresh attempt.
      if (res.response.status !== 504 && idemInput) {
        idemInput.value = generateIdempotencyKey();
        usedKeyOnAttempt = false;
      }
      const code = res.data && res.data.error ? res.data.error.code : "ERROR";
      showBanner(
        errEl,
        code + ": " + extractErrorMessage(res.data, "Checkout could not be completed."),
        true
      );
    });
  }

  // Cancel order form on /orders/{order_id} with Idempotency-Key header
  const cancelForm = document.getElementById("cancel-order-form");
  if (cancelForm) {
    const cancelIdemInput = document.getElementById("cancel-idempotency-key");
    const reasonInput = document.getElementById("cancel-reason-input");
    let cancelAttempted = false;

    if (reasonInput) {
      reasonInput.addEventListener("input", function () {
        if (cancelAttempted && cancelIdemInput) {
          cancelIdemInput.value = generateIdempotencyKey();
          cancelAttempted = false;
        }
      });
    }

    cancelForm.addEventListener("submit", async function (ev) {
      ev.preventDefault();
      const errEl = document.getElementById("cancel-error");
      const btn = cancelForm.querySelector('[data-testid="cancel-order-btn"]');
      hideBanner(errEl);

      if (cancelIdemInput && !cancelIdemInput.value) {
        cancelIdemInput.value = generateIdempotencyKey();
      }
      const idemKey = cancelIdemInput ? cancelIdemInput.value : generateIdempotencyKey();
      cancelAttempted = true;

      const reason = reasonInput ? reasonInput.value.trim() : "";
      if (btn) {
        btn.disabled = true;
      }
      const res = await apiRequest("/api/v1/orders/" + cancelForm.dataset.orderId + "/cancel", {
        method: "POST",
        headers: { "Idempotency-Key": idemKey },
        json: { reason: reason || null },
      });
      if (btn) {
        btn.disabled = false;
      }

      if (res.response.ok) {
        window.location.reload();
        return;
      }
      if (res.response.status !== 504 && cancelIdemInput) {
        cancelIdemInput.value = generateIdempotencyKey();
        cancelAttempted = false;
      }
      showBanner(errEl, extractErrorMessage(res.data, "Could not cancel order."), true);
    });
  }
})();
