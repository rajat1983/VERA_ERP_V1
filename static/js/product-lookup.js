(function () {
    const csrf = (document.querySelector('meta[name="csrf-token"]') || {}).content || "";

    function bindLookup(opts) {
        const search = document.getElementById(opts.searchId);
        const hidden = document.getElementById(opts.hiddenId);
        const results = document.getElementById(opts.resultsId);
        if (!search || !hidden || !results) {
            return;
        }

        let timer = null;
        let latest = "";
        let items = [];
        let activeIndex = -1;
        const valueKey = opts.valueKey || "name";
        const displayKey = opts.displayKey || "name";

        function hide() {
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

        function selectRow(row) {
            hidden.value = row[valueKey] || row.name || "";
            search.value = row[displayKey] || row.name || "";
            hide();
        }

        function createNew(prefill) {
            hide();
            if (!window.Swal) {
                return;
            }
            const parentModal = document.getElementById("quickProductModal");
            const insideModal = parentModal && parentModal.classList.contains("show");
            Swal.fire({
                title: "Add " + opts.noun,
                input: "text",
                inputValue: (prefill || "").trim(),
                inputPlaceholder: opts.noun + " name",
                showCancelButton: true,
                confirmButtonText: "Save",
                heightAuto: false,
                allowEnterKey: true,
                target: insideModal ? parentModal : "body",
                didOpen: function () {
                    const input = Swal.getInput();
                    if (!input) {
                        return;
                    }
                    input.removeAttribute("disabled");
                    input.removeAttribute("readonly");
                    input.removeAttribute("aria-hidden");
                    input.tabIndex = 0;
                    setTimeout(function () {
                        input.focus();
                        input.select();
                    }, 50);
                },
                preConfirm: function (value) {
                    const name = (value || "").trim();
                    if (!name) {
                        Swal.showValidationMessage("A name is required.");
                        return false;
                    }
                    return fetch(opts.addUrl, {
                        method: "POST",
                        headers: {
                            "Content-Type": "application/json",
                            Accept: "application/json",
                            "X-CSRF-Token": csrf
                        },
                        body: JSON.stringify({ name: name, csrf_token: csrf })
                    })
                        .then(function (res) {
                            return res.json().then(function (body) {
                                return { ok: res.ok, body: body };
                            });
                        })
                        .then(function (payload) {
                            if (!payload.body || !payload.body.ok) {
                                throw new Error(
                                    (payload.body && payload.body.error) || "Could not save."
                                );
                            }
                            return payload.body;
                        })
                        .catch(function (err) {
                            Swal.showValidationMessage(err.message || "Could not save.");
                        });
                }
            }).then(function (result) {
                if (result.isConfirmed && result.value) {
                    selectRow(result.value);
                }
            });
        }

        function render(query, matches) {
            results.innerHTML = "";
            items = matches || [];
            items.forEach(function (row, index) {
                const btn = document.createElement("button");
                btn.type = "button";
                btn.className = "customer-suggest-item";
                btn.setAttribute("data-suggest-index", String(index));
                btn.textContent = row[displayKey] || row.name || "";
                btn.addEventListener("mousedown", function (e) {
                    e.preventDefault();
                    selectRow(row);
                });
                results.appendChild(btn);
            });
            const add = document.createElement("button");
            add.type = "button";
            add.className = "customer-suggest-item customer-suggest-add";
            add.setAttribute("data-suggest-index", String(items.length));
            add.textContent = "+ Add new " + opts.noun;
            add.addEventListener("mousedown", function (e) {
                e.preventDefault();
                createNew(query);
            });
            results.appendChild(add);
            items = items.concat([{ type: "add" }]);
            results.hidden = false;
            search.setAttribute("aria-expanded", "true");
            activeIndex = 0;
            highlight();
        }

        function fetchMatches(query) {
            latest = query;
            fetch(opts.listUrl + "?q=" + encodeURIComponent(query))
                .then(function (res) { return res.json(); })
                .then(function (data) {
                    if (query !== latest) return;
                    render(query, Array.isArray(data) ? data : []);
                })
                .catch(function () {
                    render(query, []);
                });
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
                if (chosen.type === "add") {
                    createNew(search.value.trim());
                } else {
                    selectRow(chosen);
                }
            } else if (e.key === "Escape") {
                hide();
            }
        });

        search.addEventListener("blur", function () {
            setTimeout(hide, 150);
        });
    }

    bindLookup({
        searchId: "category_search",
        hiddenId: "category",
        resultsId: "category_results",
        listUrl: "/products/categories",
        addUrl: "/products/categories/quick-add",
        noun: "category",
        valueKey: "name",
        displayKey: "name"
    });
    bindLookup({
        searchId: "unit_search",
        hiddenId: "unit",
        resultsId: "unit_results",
        listUrl: "/products/units",
        addUrl: "/products/units/quick-add",
        noun: "unit",
        valueKey: "name",
        displayKey: "name"
    });
    bindLookup({
        searchId: "type_search",
        hiddenId: "product_type",
        resultsId: "type_results",
        listUrl: "/products/types",
        addUrl: "/products/types/quick-add",
        noun: "product type",
        valueKey: "code",
        displayKey: "name"
    });
    bindLookup({
        searchId: "brand_search",
        hiddenId: "brand",
        resultsId: "brand_results",
        listUrl: "/products/brands",
        addUrl: "/products/brands/quick-add",
        noun: "brand",
        valueKey: "name",
        displayKey: "name"
    });
})();
