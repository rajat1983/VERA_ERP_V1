// ========================================
// Purchase Module JavaScript
// ========================================

document.addEventListener("DOMContentLoaded", function () {

    initializePurchase();

});

// ========================================
// Initialize
// ========================================

function initializePurchase() {

    bindRemoveRow();
    bindProductSelection();
    bindExpiryChecks();
    calculateTotals();
    bindEnterNavigation();

}

function isoToday() {
    const now = new Date();
    const month = String(now.getMonth() + 1).padStart(2, "0");
    const day = String(now.getDate()).padStart(2, "0");
    return `${now.getFullYear()}-${month}-${day}`;
}

function parseISODate(value) {
    if (!value) {
        return null;
    }
    const parts = value.split("-").map(Number);
    if (parts.length < 3 || !parts[0] || !parts[1] || !parts[2]) {
        return null;
    }
    return new Date(parts[0], parts[1] - 1, parts[2]);
}

function addMonths(day, months) {
    return new Date(day.getFullYear(), day.getMonth() + months, day.getDate());
}

function startOfToday() {
    const now = new Date();
    return new Date(now.getFullYear(), now.getMonth(), now.getDate());
}

function expiryStatus(value) {
    const exp = parseISODate(value);
    if (!exp) {
        return "empty";
    }
    const today = startOfToday();
    if (exp < today) {
        return "expired";
    }
    if (exp < addMonths(today, 6)) {
        return "near";
    }
    return "ok";
}

function bindExpiryChecks() {
    const table = document.getElementById("items_table");
    if (!table) {
        return;
    }
    const min = isoToday();
    table.querySelectorAll(".expiry").forEach((input) => {
        input.setAttribute("min", min);
    });
    table.addEventListener("change", function (event) {
        if (!event.target.classList.contains("expiry")) {
            return;
        }
        handleExpiryInput(event.target);
    });
}

function handleExpiryInput(input) {
    const status = expiryStatus(input.value);
    if (status === "expired") {
        input.value = "";
        input.removeAttribute("data-near-acked");
        Swal.fire({
            icon: "error",
            title: "Expiry date not allowed",
            text: "Expiry date cannot be earlier than today. This product cannot be added with that date.",
        });
        return;
    }
    if (status === "near") {
        input.setAttribute("data-near-acked", "1");
        Swal.fire({
            icon: "warning",
            title: "Expiry within 6 months",
            text: "This product expires in less than 6 months. You can still add it.",
        });
        return;
    }
    input.removeAttribute("data-near-acked");
}

// ========================================
// Add Product Row
// ========================================

function addRow() {

    const table = document.getElementById("items_table");

    const firstRow = table.rows[0];

    const newRow = firstRow.cloneNode(true);

    newRow.querySelectorAll("input").forEach(input => {
        if (input.type !== "hidden" || input.classList.contains("product")) {
            input.value = "";
        }
        if (input.classList.contains("selling")) {
            input.setAttribute("data-selling-locked", "0");
        }
        if (input.classList.contains("product")) {
            input.dataset.price = "";
            input.dataset.tax = "";
            input.dataset.mrp = "";
            input.dataset.selling = "";
        }
        if (input.classList.contains("product-search")) {
            delete input.dataset.bound;
        }
    });

    newRow.querySelectorAll("select").forEach(select => {
        select.selectedIndex = 0;
    });

    const qty = newRow.querySelector(".qty");
    if (qty) qty.value = "1";
    newRow.querySelector(".line-total").value = "0.00";
    const expiry = newRow.querySelector(".expiry");
    if (expiry) {
        expiry.setAttribute("min", isoToday());
        expiry.removeAttribute("data-near-acked");
    }
    const results = newRow.querySelector(".product-results");
    if (results) {
        results.hidden = true;
        results.innerHTML = "";
    }

    table.appendChild(newRow);

    calculateTotals();

    const productSearch = newRow.querySelector(".product-search");
    if (productSearch) {
        productSearch.focus();
    }

}
function markupRate() {
    const field = document.getElementById("markup_percent");
    let pct = field ? parseFloat(field.value) : 10;
    if (isNaN(pct) || pct < 0) pct = 10;
    return pct / 100;
}

function suggestedSelling(cost) {
    return (cost * (1 + markupRate())).toFixed(2);
}

function applySuggestedSelling(row) {
    const selling = row.querySelector(".selling");
    if (!selling || selling.getAttribute("data-selling-locked") === "1") {
        return;
    }
    const price = parseFloat(row.querySelector(".price").value) || 0;
    selling.value = price ? suggestedSelling(price) : "";
}

function bindEnterNavigation() {

    document.addEventListener("keydown", function (e) {

        if (e.key !== "Enter")
            return;

        const row = e.target.closest("tr");

        if (!row)
            return;

        e.preventDefault();

        if (e.target.classList.contains("product-search") || e.target.id === "vendor_search") {
            return;
        }

        if (e.target.classList.contains("product")) {
            row.querySelector(".qty").focus();
        } else if (e.target.classList.contains("qty")) {
            row.querySelector(".price").focus();
        } else if (e.target.classList.contains("price")) {
            row.querySelector(".gst").focus();
        } else if (e.target.classList.contains("gst")) {
            row.querySelector(".mrp").focus();
        } else if (e.target.classList.contains("mrp")) {
            row.querySelector(".selling").focus();
        } else if (e.target.classList.contains("selling")) {
            const rows = document.querySelectorAll("#items_table tr");
            const isLastRow = row === rows[rows.length - 1];
            if (isLastRow) {
                addRow();
            } else {
                const nextSearch = row.nextElementSibling.querySelector(".product-search");
                (nextSearch || row.nextElementSibling.querySelector(".product")).focus();
            }
        }

    });

}

// ========================================
// Remove Row
// ========================================

// function bindRemoveRow() {

//     document.addEventListener("click", function (e) {

//         if (!e.target.classList.contains("remove-row"))
//             return;

//         const rows = document.querySelectorAll("#items_table tr");

//         if (rows.length === 1) {

//             alert("At least one item is required.");

//             return;

//         }

//         e.target.closest("tr").remove();

//     });

// }
function calculateTotals() {

    let subtotal = 0;
    let gst = 0;

    document.querySelectorAll("#items_table tr").forEach(row => {

        const qty =
            parseFloat(row.querySelector(".qty").value) || 0;

        const price =
            parseFloat(row.querySelector(".price").value) || 0;

        const exclusive = qty * price;
        const gstField = row.querySelector(".gst");
        const tax = gstField ? (parseFloat(gstField.value) || 0) : 0;
        const lineGst = exclusive * tax / 100;
        const inclusive = exclusive + lineGst;

        row.querySelector(".line-total").value = inclusive.toFixed(2);

        subtotal += exclusive;
        gst += lineGst;

    });

    const discountInput = document.getElementById("discount_input");
    let discountPercent = discountInput ? (parseFloat(discountInput.value) || 0) : 0;
    if (discountPercent < 0) discountPercent = 0;
    if (discountPercent > 100) discountPercent = 100;
    const discountAmount = subtotal * discountPercent / 100;
    const grandTotal = subtotal - discountAmount + gst;

    const subtotalEl = document.getElementById("subtotal");
    const discountEl = document.getElementById("discount");
    const gstEl = document.getElementById("gst_total");
    if (subtotalEl) subtotalEl.innerText = subtotal.toFixed(2);
    if (discountEl) discountEl.innerText = discountAmount.toFixed(2);
    if (gstEl) gstEl.innerText = gst.toFixed(2);

    document.getElementById("grandTotal").innerText =
        grandTotal.toFixed(2);

}

document.addEventListener("input", function(e){

    if (e.target.classList.contains("price")) {
        applySuggestedSelling(e.target.closest("tr"));
    }
    if (e.target.classList.contains("selling")) {
        e.target.setAttribute("data-selling-locked", "1");
    }
    if (e.target.id === "markup_percent") {
        document.querySelectorAll("#items_table tr").forEach(applySuggestedSelling);
    }
    if(
        e.target.classList.contains("qty") ||
        e.target.classList.contains("price") ||
        e.target.classList.contains("gst") ||
        e.target.id === "discount_input" ||
        e.target.id === "markup_percent"
    ){

        calculateTotals();

    }

});
// ========================================
// Remove Row
// ========================================

function bindRemoveRow() {

    document.addEventListener("click", function (e) {

        const btn = e.target.closest(".remove-row");
        if (!btn) return;

        const rows = document.querySelectorAll("#items_table tr");

        if (rows.length === 1) {

            alert("At least one item is required.");
            return;

        }

        Swal.fire({
    title: "Remove Item?",
    text: "Do you want to remove this product from the purchase?",
    icon: "warning",
    showCancelButton: true,
    confirmButtonText: "Yes, Remove",
    cancelButtonText: "Cancel"

    }).then((result) => {

        if (result.isConfirmed) {

            e.target.closest("tr").remove();

            calculateTotals();

        }

    });

        // Recalculate Grand Total
        calculateTotals();

    });

}
// ========================================
// Product Change
// ========================================

function bindProductSelection() {

    document.addEventListener("change", function (e) {

        if (!e.target.classList.contains("product"))
            return;

        if (!validateDuplicateProducts(e.target))
            return;

        const row = e.target.closest("tr");

        const cost = parseFloat(e.target.dataset.price || 0) || 0;
        row.querySelector(".price").value = cost || "";
        row.querySelector(".gst").value = e.target.dataset.tax || 0;
        row.querySelector(".mrp").value = e.target.dataset.mrp || "";
        const selling = row.querySelector(".selling");
        selling.setAttribute("data-selling-locked", "0");
        selling.value = cost ? suggestedSelling(cost) : "";
        calculateTotals();

    });

}

    // ========================================
// Prevent Duplicate Products
// ========================================

function validateDuplicateProducts(currentSelect) {

    const selectedValue = currentSelect.value;

    if (!selectedValue) return true;

    const selects = document.querySelectorAll(".product");

    let count = 0;

    selects.forEach(select => {

        if (select.value === selectedValue) {
            count++;
        }

    });

    if (count > 1) {

        alert("This product has already been added.");

        currentSelect.value = "";
        const search = currentSelect.closest("tr").querySelector(".product-search");
        if (search) {
            search.value = "";
        }

        const row = currentSelect.closest("tr");

        row.querySelector(".price").value = "";
        row.querySelector(".qty").value = "1";
        const gst = row.querySelector(".gst");
        const mrp = row.querySelector(".mrp");
        const selling = row.querySelector(".selling");
        if (gst) gst.value = "";
        if (mrp) mrp.value = "";
        if (selling) {
            selling.value = "";
            selling.setAttribute("data-selling-locked", "0");
        }
        row.querySelector(".line-total").value = "0.00";

        calculateTotals();

        return false;
    }

    return true;
}
// ==========================================
// Save Purchase Confirmation
// ==========================================

function confirmPurchaseSubmit(event) {

    event.preventDefault();

    const vendorId = document.getElementById("vendor_id");
    if (vendorId && !vendorId.value) {
        Swal.fire({
            icon: "warning",
            title: "Vendor required",
            text: "Search and select a vendor, or add a new one.",
        });
        return;
    }

    const table = document.getElementById("items_table");
    if (table && table.dataset.requireBatch === "1") {
        const rows = table.querySelectorAll("tr");
        for (const row of rows) {
            const product = row.querySelector(".product");
            if (!product || !product.value) {
                continue;
            }
            const batch = row.querySelector(".batch");
            const expiry = row.querySelector(".expiry");
            if (!batch || !batch.value.trim() || !expiry || !expiry.value) {
                Swal.fire({
                    icon: "warning",
                    title: "Batch & expiry required",
                    text: "Medicine shops must enter batch number and expiry date on every line.",
                });
                return;
            }
        }
    }

    let expiredLine = false;
    let nearExpiry = false;
    if (table) {
        table.querySelectorAll("tr").forEach((row) => {
            const product = row.querySelector(".product");
            const expiry = row.querySelector(".expiry");
            if (!product || !product.value || !expiry || !expiry.value) {
                return;
            }
            const status = expiryStatus(expiry.value);
            if (status === "expired") {
                expiredLine = true;
            }
            if (status === "near" && expiry.getAttribute("data-near-acked") !== "1") {
                nearExpiry = true;
            }
        });
    }
    if (expiredLine) {
        Swal.fire({
            icon: "error",
            title: "Expiry date not allowed",
            text: "Expiry date cannot be earlier than today. That product cannot be added.",
        });
        return;
    }

    const isEdit = window.location.pathname.includes("/edit/");
    const saveTitle = isEdit ? "Update Purchase?" : "Save Purchase?";
    const saveText = nearExpiry
        ? "One or more products expire in less than 6 months. You can still save this purchase."
        : (isEdit
            ? "Do you want to update this purchase?"
            : "Do you want to save this purchase?");

    Swal.fire({
        title: saveTitle,
        text: saveText,
        icon: nearExpiry ? "warning" : "question",
        showCancelButton: true,
        confirmButtonText: isEdit ? "Yes, Update" : "Yes, Save",
        cancelButtonText: "Cancel"

    }).then((result) => {

        if (result.isConfirmed) {

            document.getElementById("purchaseForm").submit();

        }

    });

}


// ==========================================
// Cancel Confirmation
// ==========================================

function confirmPurchaseCancel(url) {

    Swal.fire({
        title: "Cancel?",
        text: "Unsaved changes will be lost.",
        icon: "warning",
        showCancelButton: true,
        confirmButtonText: "Yes",
        cancelButtonText: "Continue Editing"

    }).then((result) => {

        if (result.isConfirmed) {

            window.location.href = url;

        }

    });

}
