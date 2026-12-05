(function () {
    const csrf = (document.querySelector('meta[name="csrf-token"]') || {}).content || "";

    function escapeHtml(value) {
        return String(value == null ? "" : value)
            .replace(/&/g, "&amp;")
            .replace(/</g, "&lt;")
            .replace(/>/g, "&gt;")
            .replace(/"/g, "&quot;");
    }

    function isPurchaseAdd() {
        const form = document.getElementById("purchaseForm");
        return !form || form.getAttribute("data-purchase-mode") !== "edit";
    }

    function vendorLabel(name, phone) {
        if (phone) {
            return name + " (" + phone + ")";
        }
        return name || "";
    }

    function productLabel(name, sku) {
        if (sku) {
            return name + " (" + sku + ")";
        }
        return name || "";
    }

    function suggestPanel() {
        let el = document.getElementById("purchase-suggest-panel");
        if (!el) {
            el = document.createElement("div");
            el.id = "purchase-suggest-panel";
            el.className = "customer-suggest purchase-suggest-panel";
            el.setAttribute("role", "listbox");
            el.hidden = true;
            document.body.appendChild(el);
        }
        return el;
    }

    function placeSuggestPanel(anchor) {
        const panel = suggestPanel();
        const rect = anchor.getBoundingClientRect();
        const width = Math.max(rect.width, 260);
        let left = rect.left;
        if (left + width > window.innerWidth - 8) {
            left = Math.max(8, window.innerWidth - width - 8);
        }
        panel.style.left = left + "px";
        panel.style.top = (rect.bottom + 4) + "px";
        panel.style.width = width + "px";
        panel.hidden = false;
        return panel;
    }

    function parseJson(res) {
        return res.text().then(function (raw) {
            var body = {};
            try {
                body = raw ? JSON.parse(raw) : {};
            } catch (err) {
                body = { error: "Could not save. Refresh the page and try again." };
            }
            return { ok: res.ok, body: body };
        });
    }

    function setBusy(btn, busy) {
        if (!btn) {
            return;
        }
        btn.disabled = !!busy;
        const spin = btn.querySelector(".spinner-border");
        const label = btn.querySelector(".quick-save-label");
        if (spin) {
            spin.classList.toggle("d-none", !busy);
        }
        if (label) {
            label.classList.toggle("d-none", !!busy);
        }
    }

    function showAlert(el, type, text) {
        if (!el) {
            return;
        }
        el.className = "alert alert-" + type;
        el.textContent = text;
        el.classList.remove("d-none");
    }

    function hideAlert(el) {
        if (!el) {
            return;
        }
        el.className = "alert d-none";
        el.textContent = "";
    }

    function applyProductRow(hidden, product) {
        if (!hidden || !product) {
            return;
        }
        hidden.value = String(product.id);
        hidden.dataset.price = product.cost_price != null ? String(product.cost_price) : "0";
        hidden.dataset.tax = product.tax_rate != null ? String(product.tax_rate) : "0";
        hidden.dataset.mrp = product.mrp != null ? String(product.mrp) : "";
        hidden.dataset.selling = product.selling_price != null ? String(product.selling_price) : "";
        hidden.dispatchEvent(new Event("change", { bubbles: true }));
        const search = hidden.closest("td") && hidden.closest("td").querySelector(".product-search");
        if (search) {
            search.value = productLabel(product.name, product.sku);
        }
    }

    function initVendorCombobox() {
        const search = document.getElementById("vendor_search");
        const hidden = document.getElementById("vendor_id");
        const results = document.getElementById("vendor_results");
        const modalEl = document.getElementById("quickVendorModal");
        if (!search || !hidden || !results) {
            return;
        }

        let debounceTimer = null;
        let latestQuery = "";
        let items = [];
        let activeIndex = -1;
        let selectedLock = !!hidden.value;

        function hideResults() {
            results.hidden = true;
            results.innerHTML = "";
            search.setAttribute("aria-expanded", "false");
            activeIndex = -1;
            items = [];
        }

        function highlight() {
            results.querySelectorAll("[data-suggest-index]").forEach(function (row, i) {
                row.classList.toggle("is-highlighted", i === activeIndex);
            });
        }

        function selectVendor(id, name, phone, status) {
            if (String(status || "active").toLowerCase() !== "active") {
                hidden.value = "";
                selectedLock = false;
                search.value = "";
                hideResults();
                return false;
            }
            hidden.value = String(id);
            selectedLock = true;
            search.value = vendorLabel(name, phone);
            hideResults();
            return true;
        }

        window.selectPurchaseVendor = selectVendor;

        function openAddModal(prefill) {
            hideResults();
            hideAlert(document.getElementById("quickVendorAlert"));
            const nameInput = document.getElementById("quick_vendor_name");
            const phoneInput = document.getElementById("quick_vendor_phone");
            const digits = (prefill || "").replace(/\D/g, "");
            if (nameInput) {
                nameInput.value = digits.length === (prefill || "").trim().length ? "" : (prefill || "").trim();
            }
            if (phoneInput) {
                phoneInput.value = digits.length >= 8 ? digits.slice(0, 10) : "";
            }
            ["quick_vendor_email", "quick_vendor_gst", "quick_vendor_address", "pincode", "city", "state"].forEach(function (id) {
                const el = document.getElementById(id);
                if (el) {
                    el.value = "";
                }
            });
            const status = document.getElementById("quick_vendor_status");
            if (status) {
                status.value = "active";
            }
            if (modalEl && window.bootstrap) {
                window.bootstrap.Modal.getOrCreateInstance(modalEl).show();
            }
        }

        function render(query, matches) {
            results.innerHTML = "";
            items = matches || [];
            items.forEach(function (row, index) {
                const btn = document.createElement("button");
                btn.type = "button";
                btn.className = "customer-suggest-item";
                btn.setAttribute("data-suggest-index", String(index));
                btn.innerHTML =
                    "<span>" + escapeHtml(row.name) + "</span>" +
                    "<small>" + escapeHtml((row.phone || "") + (row.vendor_code ? " · " + row.vendor_code : "")) + "</small>";
                btn.addEventListener("mousedown", function (e) {
                    e.preventDefault();
                    selectVendor(row.id, row.name, row.phone, row.status);
                });
                results.appendChild(btn);
            });
            const add = document.createElement("button");
            add.type = "button";
            add.className = "customer-suggest-item customer-suggest-add";
            add.setAttribute("data-suggest-index", String(items.length));
            add.textContent = "+ Add New Vendor";
            add.addEventListener("mousedown", function (e) {
                e.preventDefault();
                openAddModal(query);
            });
            results.appendChild(add);
            items = items.concat([{ type: "add" }]);
            results.hidden = false;
            search.setAttribute("aria-expanded", "true");
            activeIndex = matches && matches.length ? 0 : items.length - 1;
            highlight();
        }

        function fetchMatches(query) {
            latestQuery = query;
            results.hidden = false;
            results.innerHTML = "<div class='customer-suggest-item text-muted'>Searching…</div>";
            fetch("/api/vendors/search?q=" + encodeURIComponent(query), {
                headers: { Accept: "application/json" }
            })
                .then(function (res) { return res.json(); })
                .then(function (data) {
                    if (query !== latestQuery) {
                        return;
                    }
                    render(query, Array.isArray(data) ? data : []);
                })
                .catch(function () {
                    render(query, []);
                });
        }

        search.addEventListener("input", function () {
            hidden.value = "";
            selectedLock = false;
            const query = search.value.trim();
            clearTimeout(debounceTimer);
            if (!query) {
                hideResults();
                return;
            }
            debounceTimer = setTimeout(function () {
                fetchMatches(query);
            }, 200);
        });

        search.addEventListener("focus", function () {
            if (selectedLock) {
                return;
            }
            const query = search.value.trim();
            if (query) {
                fetchMatches(query);
            }
        });

        search.addEventListener("keydown", function (e) {
            if (results.hidden) {
                return;
            }
            const max = items.length - 1;
            if (e.key === "ArrowDown") {
                e.preventDefault();
                activeIndex = activeIndex < max ? activeIndex + 1 : 0;
                highlight();
            } else if (e.key === "ArrowUp") {
                e.preventDefault();
                activeIndex = activeIndex > 0 ? activeIndex - 1 : max;
                highlight();
            } else if (e.key === "Enter") {
                if (activeIndex < 0) {
                    return;
                }
                e.preventDefault();
                const chosen = items[activeIndex];
                if (!chosen) {
                    return;
                }
                if (chosen.type === "add") {
                    openAddModal(search.value.trim());
                } else {
                    selectVendor(chosen.id, chosen.name, chosen.phone, chosen.status);
                }
            } else if (e.key === "Escape") {
                hideResults();
            }
        });

        search.addEventListener("blur", function () {
            setTimeout(hideResults, 150);
        });

        const phoneInput = document.getElementById("quick_vendor_phone");
        if (phoneInput) {
            phoneInput.addEventListener("input", function () {
                this.value = this.value.replace(/\D/g, "").substring(0, 10);
            });
        }

        const saveBtn = document.getElementById("quickVendorSave");
        if (saveBtn) {
            saveBtn.addEventListener("click", function () {
                const alertEl = document.getElementById("quickVendorAlert");
                hideAlert(alertEl);
                const name = ((document.getElementById("quick_vendor_name") || {}).value || "").trim();
                const phone = ((phoneInput && phoneInput.value) || "").replace(/\D/g, "");
                const email = ((document.getElementById("quick_vendor_email") || {}).value || "").trim();
                const gst = ((document.getElementById("quick_vendor_gst") || {}).value || "").trim();
                if (!name) {
                    showAlert(alertEl, "warning", "Vendor name is required.");
                    return;
                }
                if (phone.length !== 10) {
                    showAlert(alertEl, "warning", "Mobile number must contain exactly 10 digits.");
                    return;
                }
                setBusy(saveBtn, true);
                fetch("/api/vendors/add", {
                    method: "POST",
                    headers: {
                        "Content-Type": "application/json",
                        Accept: "application/json",
                        "X-CSRF-Token": csrf
                    },
                    body: JSON.stringify({
                        name: name,
                        phone: phone,
                        email: email,
                        gst_number: gst,
                        address: ((document.getElementById("quick_vendor_address") || {}).value || "").trim(),
                        city: ((document.getElementById("city") || {}).value || "").trim(),
                        state: ((document.getElementById("state") || {}).value || "").trim(),
                        pincode: ((document.getElementById("pincode") || {}).value || "").trim(),
                        status: "active",
                        csrf_token: csrf
                    })
                })
                    .then(parseJson)
                    .then(function (payload) {
                        setBusy(saveBtn, false);
                        if (!payload.body || !payload.body.ok) {
                            showAlert(alertEl, "danger", (payload.body && payload.body.error) || "Could not save vendor.");
                            return;
                        }
                        if (modalEl && window.bootstrap) {
                            window.bootstrap.Modal.getOrCreateInstance(modalEl).hide();
                        }
                        if (!selectVendor(payload.body.id, payload.body.name, payload.body.phone, payload.body.status)) {
                            showAlert(alertEl, "danger", "Inactive vendors cannot be selected on a purchase.");
                            return;
                        }
                        if (window.Swal) {
                            Swal.fire({ icon: "success", title: "Vendor added", timer: 1400, showConfirmButton: false });
                        }
                    })
                    .catch(function () {
                        setBusy(saveBtn, false);
                        showAlert(alertEl, "danger", "Could not save vendor. Please try again.");
                    });
            });
        }
    }

    function bindProductRow(row) {
        const search = row.querySelector(".product-search");
        const hidden = row.querySelector(".product");
        if (!search || !hidden || search.dataset.bound === "1") {
            return;
        }
        search.dataset.bound = "1";

        let debounceTimer = null;
        let latestQuery = "";
        let items = [];
        let activeIndex = -1;
        let selectedLock = !!hidden.value;

        function panelIsMine() {
            const panel = suggestPanel();
            return panel._owner === search && !panel.hidden;
        }

        function hideResults() {
            const panel = suggestPanel();
            if (panel._owner === search) {
                panel.hidden = true;
                panel.innerHTML = "";
                panel._owner = null;
            }
            search.setAttribute("aria-expanded", "false");
            activeIndex = -1;
            items = [];
        }

        function highlight() {
            suggestPanel().querySelectorAll("[data-suggest-index]").forEach(function (el, i) {
                el.classList.toggle("is-highlighted", i === activeIndex);
            });
        }

        function selectProduct(product) {
            selectedLock = true;
            applyProductRow(hidden, product);
            hideResults();
        }

        function openAddModal(prefill) {
            hideResults();
            window._purchaseProductTarget = hidden;
            hideAlert(document.getElementById("quickProductAlert"));
            const nameInput = document.getElementById("quick_product_name");
            if (nameInput) {
                nameInput.value = (prefill || "").trim();
            }
            const stockInput = document.getElementById("quick_product_stock");
            if (stockInput) {
                stockInput.value = "0";
            }
            const statusInput = document.getElementById("quick_product_status");
            if (statusInput) {
                statusInput.value = "active";
            }
            const modalEl = document.getElementById("quickProductModal");
            if (modalEl && window.bootstrap) {
                window.bootstrap.Modal.getOrCreateInstance(modalEl).show();
            }
        }

        function render(query, matches) {
            const panel = placeSuggestPanel(search);
            panel._owner = search;
            panel.innerHTML = "";
            items = matches || [];
            items.forEach(function (rowItem, index) {
                const btn = document.createElement("button");
                btn.type = "button";
                btn.className = "customer-suggest-item";
                btn.setAttribute("data-suggest-index", String(index));
                btn.innerHTML =
                    "<span>" + escapeHtml(rowItem.name) + "</span>" +
                    "<small>" + escapeHtml(rowItem.sku || rowItem.barcode || "") + "</small>";
                btn.addEventListener("mousedown", function (e) {
                    e.preventDefault();
                    selectProduct(rowItem);
                });
                panel.appendChild(btn);
            });
            const add = document.createElement("button");
            add.type = "button";
            add.className = "customer-suggest-item customer-suggest-add";
            add.setAttribute("data-suggest-index", String(items.length));
            add.textContent = "+ Add New Product";
            add.addEventListener("mousedown", function (e) {
                e.preventDefault();
                openAddModal(query);
            });
            panel.appendChild(add);
            items = items.concat([{ type: "add" }]);
            search.setAttribute("aria-expanded", "true");
            activeIndex = matches && matches.length ? 0 : items.length - 1;
            highlight();
        }

        function fetchMatches(query) {
            latestQuery = query;
            const panel = placeSuggestPanel(search);
            panel._owner = search;
            panel.innerHTML = "<div class='customer-suggest-item text-muted'>Searching…</div>";
            var url = "/product-search?q=" + encodeURIComponent(query);
            if (!isPurchaseAdd()) {
                url += "&include_inactive=1";
            }
            fetch(url, {
                headers: { Accept: "application/json" }
            })
                .then(function (res) {
                    return res.text().then(function (raw) {
                        var data = [];
                        try {
                            data = raw ? JSON.parse(raw) : [];
                        } catch (err) {
                            data = [];
                        }
                        return data;
                    });
                })
                .then(function (data) {
                    if (query !== latestQuery) {
                        return;
                    }
                    render(query, Array.isArray(data) ? data : []);
                })
                .catch(function () {
                    render(query, []);
                });
        }

        search.addEventListener("input", function () {
            hidden.value = "";
            selectedLock = false;
            const query = search.value.trim();
            clearTimeout(debounceTimer);
            if (!query) {
                hideResults();
                return;
            }
            debounceTimer = setTimeout(function () {
                fetchMatches(query);
            }, 200);
        });

        search.addEventListener("focus", function () {
            if (selectedLock) {
                return;
            }
            const query = search.value.trim();
            if (query) {
                fetchMatches(query);
            }
        });

        search.addEventListener("keydown", function (e) {
            if (!panelIsMine()) {
                return;
            }
            const max = items.length - 1;
            if (e.key === "ArrowDown") {
                e.preventDefault();
                activeIndex = activeIndex < max ? activeIndex + 1 : 0;
                highlight();
            } else if (e.key === "ArrowUp") {
                e.preventDefault();
                activeIndex = activeIndex > 0 ? activeIndex - 1 : max;
                highlight();
            } else if (e.key === "Enter") {
                if (activeIndex < 0) {
                    return;
                }
                e.preventDefault();
                const chosen = items[activeIndex];
                if (!chosen) {
                    return;
                }
                if (chosen.type === "add") {
                    openAddModal(search.value.trim());
                } else {
                    selectProduct(chosen);
                }
            } else if (e.key === "Escape") {
                hideResults();
            }
        });

        search.addEventListener("blur", function () {
            setTimeout(hideResults, 150);
        });
    }

    function initProductComboboxes() {
        const table = document.getElementById("items_table");
        if (!table) {
            return;
        }
        table.querySelectorAll("tr").forEach(bindProductRow);
        const observer = new MutationObserver(function () {
            table.querySelectorAll("tr").forEach(bindProductRow);
        });
        observer.observe(table, { childList: true });
    }

    function initProductSave() {
        const saveBtn = document.getElementById("quickProductSave");
        const modalEl = document.getElementById("quickProductModal");
        if (!saveBtn) {
            return;
        }
        saveBtn.addEventListener("click", function () {
            const alertEl = document.getElementById("quickProductAlert");
            hideAlert(alertEl);
            const name = ((document.getElementById("quick_product_name") || {}).value || "").trim();
            const category = ((document.getElementById("category") || {}).value || "").trim();
            const unit = ((document.getElementById("unit") || {}).value || "").trim();
            const productType = ((document.getElementById("product_type") || {}).value || "").trim();
            if (!name) {
                showAlert(alertEl, "warning", "Product name is required.");
                return;
            }
            if (!category) {
                showAlert(alertEl, "warning", "Category is required.");
                return;
            }
            if (!productType) {
                showAlert(alertEl, "warning", "Product type is required.");
                return;
            }
            if (!unit) {
                showAlert(alertEl, "warning", "Unit is required.");
                return;
            }
            setBusy(saveBtn, true);
            fetch("/api/products/quick-add", {
                method: "POST",
                headers: {
                    "Content-Type": "application/json",
                    Accept: "application/json",
                    "X-CSRF-Token": csrf
                },
                body: JSON.stringify({
                    name: name,
                    short_name: ((document.getElementById("quick_product_short_name") || {}).value || "").trim(),
                    brand: ((document.getElementById("brand") || {}).value || "").trim(),
                    category: category,
                    product_type: ((document.getElementById("product_type") || {}).value || "finished_goods"),
                    unit: unit,
                    status: "active",
                    barcode: ((document.getElementById("quick_product_barcode") || {}).value || "").trim(),
                    hsn_code: ((document.getElementById("quick_product_hsn") || {}).value || "").trim(),
                    stock_qty: 0,
                    reorder_level: ((document.getElementById("quick_product_reorder") || {}).value || 5),
                    description: ((document.getElementById("quick_product_description") || {}).value || "").trim(),
                    csrf_token: csrf
                })
            })
                .then(parseJson)
                .then(function (payload) {
                    setBusy(saveBtn, false);
                    if (!payload.body || !payload.body.ok) {
                        showAlert(alertEl, "danger", (payload.body && payload.body.error) || "Could not save product.");
                        return;
                    }
                    if (modalEl && window.bootstrap) {
                        window.bootstrap.Modal.getOrCreateInstance(modalEl).hide();
                    }
                    const target = window._purchaseProductTarget;
                    if (target) {
                        applyProductRow(target, payload.body);
                    }
                    if (window.Swal) {
                        Swal.fire({ icon: "success", title: "Product added", timer: 1400, showConfirmButton: false });
                    }
                })
                .catch(function () {
                    setBusy(saveBtn, false);
                    showAlert(alertEl, "danger", "Could not save product. Please try again.");
                });
        });
    }

    function boot() {
        initVendorCombobox();
        initProductComboboxes();
        initProductSave();
        window.addEventListener("scroll", function () {
            const panel = document.getElementById("purchase-suggest-panel");
            if (panel && !panel.hidden && panel._owner) {
                placeSuggestPanel(panel._owner);
            }
        }, true);
        window.addEventListener("resize", function () {
            const panel = document.getElementById("purchase-suggest-panel");
            if (panel && !panel.hidden && panel._owner) {
                placeSuggestPanel(panel._owner);
            }
        });
    }

    if (document.readyState === "loading") {
        document.addEventListener("DOMContentLoaded", boot);
    } else {
        boot();
    }
})();
