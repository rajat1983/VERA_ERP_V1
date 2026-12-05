function confirmVendorCancel(url) {

    Swal.fire({

        title: "Cancel?",

        text: "Any unsaved changes will be lost.",

        icon: "warning",

        showCancelButton: true,

        confirmButtonText: "Yes",

        cancelButtonText: "No"

    }).then((result) => {

        if (result.isConfirmed) {

            window.location.href = url;

        }

    });

}

let vendorSearchTimer = null;

function autoSearchVendor() {
    const input = document.getElementById("vendorSearch");
    if (!input) {
        return;
    }
    clearTimeout(vendorSearchTimer);
    vendorSearchTimer = setTimeout(function () {
        const base = input.getAttribute("data-vendors-url") || "/vendors";
        const q = (input.value || "").trim();
        const url = new URL(base, window.location.origin);
        if (q) {
            url.searchParams.set("q", q);
        }
        url.searchParams.set("page", "1");
        window.location.href = url.pathname + (url.search || "");
    }, 400);
}

function confirmVendorSubmit(event) {

    event.preventDefault();

    const form = document.getElementById("vendorForm");

    // Run browser validation first
    if (!form.checkValidity()) {
        form.reportValidity();
        return;
    }

    const isEdit = form.dataset.mode === "edit";

    Swal.fire({
        title: isEdit ? "Update Vendor?" : "Save Vendor?",
        text: isEdit
            ? "Do you want to update this vendor?"
            : "Do you want to save this vendor?",
        icon: "question",
        showCancelButton: true,
        confirmButtonText: isEdit ? "Yes, Update" : "Yes, Save",
        cancelButtonText: "Cancel"
    }).then((result) => {

        if (result.isConfirmed) {
            form.submit();
        }

    });

}

function searchVendor() {
    const input = document.getElementById("vendor_input");
    const hidden = document.getElementById("vendor_id");
    const list = document.getElementById("vendor_suggestions");
    if (!input || !hidden || !list) {
        return;
    }

    const q = input.value.trim();
    list.replaceChildren();

    if (q.length < 2) {
        return;
    }

    fetch("/api/vendors/search?q=" + encodeURIComponent(q))
        .then(function (response) { return response.json(); })
        .then(function (vendors) {
            list.replaceChildren();
            if (!vendors.length) {
                const empty = document.createElement("button");
                empty.type = "button";
                empty.className = "list-group-item list-group-item-action text-danger";
                empty.textContent = "No Vendor Found";
                list.appendChild(empty);
                return;
            }
            vendors.forEach(function (v) {
                const btn = document.createElement("button");
                btn.type = "button";
                btn.className = "list-group-item list-group-item-action";
                const code = v.vendor_code || "";
                const name = v.name || "";
                const strong = document.createElement("strong");
                strong.textContent = code;
                btn.appendChild(strong);
                if (code) {
                    btn.appendChild(document.createTextNode(" - "));
                }
                btn.appendChild(document.createTextNode(name));
                btn.addEventListener("click", function () {
                    input.value = (code + " " + name).trim();
                    hidden.value = v.id;
                    list.replaceChildren();
                });
                list.appendChild(btn);
            });
        })
        .catch(function (err) {
            console.error(err);
        });
}


// ==========================================
// Delete Confirmation
// ==========================================

function confirmVendorDelete(id) {
    veraConfirmPost(
        "/vendors/delete/" + id,
        "Delete Vendor?",
        "This action cannot be undone."
    );
}
