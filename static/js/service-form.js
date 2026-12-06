(function () {
    const form = document.getElementById("serviceForm");
    const search = document.getElementById("category_search");
    const hidden = document.getElementById("category");
    const results = document.getElementById("category_results");
    const modalEl = document.getElementById("quickCategoryModal");
    const nameInput = document.getElementById("name");
    const unitInput = document.getElementById("unit");
    const priceInput = document.getElementById("price");
    const activeInput = document.getElementById("is_active");
    const activePanel = document.getElementById("active_panel");
    const activeStatus = document.getElementById("active_status");
    if (!form || !search || !hidden || !results) {
        return;
    }

    const csrf = (document.querySelector('meta[name="csrf-token"]') || {}).content || "";
    const exclude = form.getAttribute("data-exclude") || "";
    const MONEY_MAX = 9999999999.99;
    let timer = null;
    let nameTimer = null;
    let latest = "";
    let items = [];
    let activeIndex = -1;
    let submitting = false;
    let nameSeq = 0;

    function setError(input, errorId, message) {
        const box = document.getElementById(errorId);
        if (!input || !box) return;
        if (message) {
            box.hidden = false;
            box.textContent = message;
            input.classList.add("is-invalid");
            input.setAttribute("aria-invalid", "true");
        } else {
            box.hidden = true;
            box.textContent = "";
            input.classList.remove("is-invalid");
            input.setAttribute("aria-invalid", "false");
        }
    }

    function hide() {
        results.hidden = true;
        results.innerHTML = "";
        search.setAttribute("aria-expanded", "false");
        search.removeAttribute("aria-activedescendant");
        activeIndex = -1;
        items = [];
    }

    function highlight() {
        results.querySelectorAll("[data-suggest-index]").forEach(function (row, i) {
            const on = i === activeIndex;
            row.classList.toggle("is-highlighted", on);
            row.setAttribute("aria-selected", on ? "true" : "false");
        });
        const current = results.querySelector('[data-suggest-index="' + activeIndex + '"]');
        if (current) {
            search.setAttribute("aria-activedescendant", current.id);
        }
    }

    function selectCategory(name) {
        hidden.value = name;
        search.value = name;
        setError(search, "category_error", "");
        hide();
    }

    function syncStatus() {
        const on = !!(activeInput && activeInput.checked);
        if (activePanel) activePanel.classList.toggle("is-inactive", !on);
        if (activeStatus) {
            activeStatus.textContent = on
                ? "Available for new POS sales"
                : "Hidden from new POS sales. Past bills stay unchanged.";
        }
    }

    function openAdd(prefill) {
        hide();
        const input = document.getElementById("quick_category_name");
        const err = document.getElementById("quick_category_error");
        if (err) {
            err.hidden = true;
            err.textContent = "";
        }
        if (input) {
            input.classList.remove("is-invalid");
            input.value = (prefill || "").trim();
        }
        if (modalEl && window.bootstrap) {
            window.bootstrap.Modal.getOrCreateInstance(modalEl).show();
            setTimeout(function () {
                if (input) input.focus();
            }, 200);
        }
    }

    function render(query, matches) {
        results.innerHTML = "";
        items = [];
        (matches || []).forEach(function (row) {
            items.push(row);
        });
        const exact = items.some(function (row) {
            return String(row.name || "").toLowerCase() === query.toLowerCase();
        });
        if (query && !exact) {
            items.push({ type: "add", label: query });
        } else if (!items.length) {
            items.push({ type: "add", label: query });
        }
        items.forEach(function (row, index) {
            const btn = document.createElement("button");
            btn.type = "button";
            btn.id = "category_option_" + index;
            btn.className = "customer-suggest-item" + (row.type === "add" ? " customer-suggest-add" : "");
            btn.setAttribute("role", "option");
            btn.setAttribute("data-suggest-index", String(index));
            btn.setAttribute("aria-selected", "false");
            btn.textContent = row.type === "add" ? "+ Add new category" : row.name;
            btn.addEventListener("mousedown", function (e) {
                e.preventDefault();
                if (row.type === "add") openAdd(query);
                else selectCategory(row.name);
            });
            results.appendChild(btn);
        });
        results.hidden = false;
        search.setAttribute("aria-expanded", "true");
        activeIndex = 0;
        highlight();
    }

    function fetchMatches(query) {
        latest = query;
        fetch("/services/categories?q=" + encodeURIComponent(query), { headers: { Accept: "application/json" } })
            .then(function (res) { return res.json(); })
            .then(function (data) {
                if (query !== latest) return;
                render(query, Array.isArray(data) ? data : []);
            })
            .catch(function () {
                if (query !== latest) return;
                render(query, []);
            });
    }

    function groupedPriceOk(text) {
        if (text.indexOf(",") === -1) return true;
        const western = /^\d{1,3}(?:,\d{3})+(?:\.\d+)?$/;
        const indian = /^\d{1,2}(?:,\d{2})*(?:,\d{3})(?:\.\d+)?$/;
        return western.test(text) || indian.test(text);
    }

    function priceMessage(raw) {
        const original = String(raw || "").trim();
        if (!original) return "Default price is required.";
        if (!groupedPriceOk(original)) return "Default price is not a valid number.";
        const text = original.replace(/,/g, "");
        const lowered = text.toLowerCase();
        if (["nan", "inf", "+inf", "-inf", "infinity", "+infinity", "-infinity"].indexOf(lowered) !== -1) {
            return "Default price must be a finite number.";
        }
        if (!/^\d+(\.\d+)?$/.test(text)) return "Default price is not a valid number.";
        const amount = Number(text);
        if (!Number.isFinite(amount)) return "Default price must be a finite number.";
        if (amount < 0) return "Default price cannot be negative.";
        if (amount > MONEY_MAX) return "Default price is too large.";
        const parts = text.split(".");
        if (parts[1] && parts[1].length > 2) return "Default price can have at most two decimal places.";
        return "";
    }

    function checkName() {
        if (!nameInput) return Promise.resolve(true);
        const seq = ++nameSeq;
        const name = nameInput.value.trim();
        if (!name) {
            setError(nameInput, "name_error", "Name is required.");
            return Promise.resolve(false);
        }
        if (name.length > 160) {
            setError(nameInput, "name_error", "Name is too long.");
            return Promise.resolve(false);
        }
        const params = new URLSearchParams({ name: name });
        if (exclude) params.set("exclude", exclude);
        return fetch("/services/name-available?" + params.toString(), { headers: { Accept: "application/json" } })
            .then(function (res) {
                if (!res.ok) throw new Error("name check failed");
                return res.json();
            })
            .then(function (body) {
                if (seq !== nameSeq || nameInput.value.trim() !== name) return null;
                if (!body || body.available === false) {
                    setError(nameInput, "name_error", (body && body.error) || "A service with this name already exists.");
                    return false;
                }
                setError(nameInput, "name_error", "");
                return true;
            })
            .catch(function () {
                if (seq !== nameSeq || nameInput.value.trim() !== name) return null;
                setError(
                    nameInput,
                    "name_error",
                    "Could not check whether this name is already used. Check your connection and try again."
                );
                return false;
            });
    }

    function validateLocal() {
        let ok = true;
        if (nameInput && !nameInput.value.trim()) {
            setError(nameInput, "name_error", "Name is required.");
            ok = false;
        }
        if (unitInput && !unitInput.value) {
            setError(unitInput, "unit_error", "Select a unit.");
            ok = false;
        } else if (unitInput) {
            setError(unitInput, "unit_error", "");
        }
        const priceErr = priceMessage(priceInput ? priceInput.value : "");
        setError(priceInput, "price_error", priceErr);
        if (priceErr) ok = false;
        const category = (search.value || "").trim();
        if (category.length > 80) {
            setError(search, "category_error", "Category name is too long.");
            ok = false;
        } else {
            setError(search, "category_error", "");
            hidden.value = category;
        }
        return ok;
    }

    search.addEventListener("focus", function () {
        fetchMatches(search.value.trim());
    });

    search.addEventListener("input", function () {
        hidden.value = search.value.trim();
        clearTimeout(timer);
        timer = setTimeout(function () {
            fetchMatches(search.value.trim());
        }, 180);
    });

    search.addEventListener("keydown", function (e) {
        if (results.hidden) return;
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
            if (activeIndex < 0 || !items[activeIndex]) return;
            e.preventDefault();
            const chosen = items[activeIndex];
            if (chosen.type === "add") openAdd(search.value.trim());
            else selectCategory(chosen.name);
        } else if (e.key === "Escape") {
            hide();
        }
    });

    search.addEventListener("blur", function () {
        setTimeout(hide, 150);
    });

    if (nameInput) {
        nameInput.addEventListener("input", function () {
            clearTimeout(nameTimer);
            nameTimer = setTimeout(checkName, 280);
        });
        nameInput.addEventListener("blur", checkName);
    }

    if (priceInput) {
        priceInput.addEventListener("input", function () {
            setError(priceInput, "price_error", priceMessage(priceInput.value));
        });
        priceInput.addEventListener("blur", function () {
            const message = priceMessage(priceInput.value);
            setError(priceInput, "price_error", message);
            if (!message && priceInput.value.trim() !== "") {
                priceInput.value = Number(priceInput.value.trim().replace(/,/g, "")).toFixed(2);
            }
        });
    }

    if (unitInput) {
        unitInput.addEventListener("change", function () {
            setError(unitInput, "unit_error", unitInput.value ? "" : "Select a unit.");
        });
    }

    if (activeInput) {
        activeInput.addEventListener("change", syncStatus);
        syncStatus();
    }

    form.addEventListener("submit", function (event) {
        if (submitting) {
            event.preventDefault();
            return;
        }
        if (form.getAttribute("data-ready") === "1") {
            submitting = true;
            form.setAttribute("aria-busy", "true");
            form.querySelectorAll("button[type=submit]").forEach(function (btn) {
                btn.disabled = true;
                if (btn === event.submitter) {
                    btn.innerHTML = '<span class="spinner-border spinner-border-sm me-1" role="status" aria-hidden="true"></span>Saving';
                }
            });
            return;
        }
        event.preventDefault();
        hidden.value = search.value.trim();
        if (!validateLocal()) {
            const first = form.querySelector(".is-invalid");
            if (first) first.focus();
            return;
        }
        const submitter = event.submitter;
        checkName().then(function (ok) {
            if (ok !== true) {
                if (ok === false && nameInput) nameInput.focus();
                return;
            }
            form.setAttribute("data-ready", "1");
            if (submitter) submitter.click();
            else form.submit();
        });
    });

    const saveBtn = document.getElementById("quickCategorySave");
    const quickInput = document.getElementById("quick_category_name");
    const quickError = document.getElementById("quick_category_error");
    if (saveBtn) {
        saveBtn.addEventListener("click", function () {
            const name = (quickInput && quickInput.value ? quickInput.value : "").trim();
            function showQuick(message) {
                if (!quickError) return;
                quickError.hidden = !message;
                quickError.textContent = message || "";
                if (quickInput) quickInput.classList.toggle("is-invalid", !!message);
            }
            if (!name) {
                showQuick("Category name is required.");
                if (quickInput) quickInput.focus();
                return;
            }
            if (name.length > 80) {
                showQuick("Category name is too long.");
                return;
            }
            showQuick("");
            saveBtn.disabled = true;
            const previous = saveBtn.textContent;
            saveBtn.innerHTML = '<span class="spinner-border spinner-border-sm me-1" role="status" aria-hidden="true"></span>Saving';
            fetch("/services/categories/quick-add", {
                method: "POST",
                headers: {
                    "Content-Type": "application/json",
                    Accept: "application/json",
                    "X-CSRF-Token": csrf
                },
                body: JSON.stringify({ name: name, csrf_token: csrf })
            })
                .then(function (res) {
                    return res.json().then(function (body) { return { ok: res.ok, body: body }; });
                })
                .then(function (payload) {
                    saveBtn.disabled = false;
                    saveBtn.textContent = previous;
                    if (!payload.body || !payload.body.ok) {
                        showQuick((payload.body && payload.body.error) || "Could not save category.");
                        return;
                    }
                    if (modalEl && window.bootstrap) {
                        window.bootstrap.Modal.getOrCreateInstance(modalEl).hide();
                    }
                    selectCategory(payload.body.name);
                })
                .catch(function () {
                    saveBtn.disabled = false;
                    saveBtn.textContent = previous;
                    showQuick("Could not save category.");
                });
        });
    }
})();
