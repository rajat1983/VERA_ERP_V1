document.addEventListener("DOMContentLoaded", function () {
    const form = document.getElementById("productEditForm");
    if (!form || form.getAttribute("data-vera-product-edit") !== "1") {
        return;
    }

    const imageInput = document.getElementById("image");
    const saveButton = document.getElementById("btnUpdateProduct");
    const alertBox = document.getElementById("productFormAlert");

    if (imageInput) {
        imageInput.addEventListener("change", function () {
            previewProductImage(this);
        });
    }

    function lookupOk(hiddenId, searchId, errorId) {
        const hidden = document.getElementById(hiddenId);
        const search = document.getElementById(searchId);
        const error = document.getElementById(errorId);
        const ok = !!(hidden && hidden.value.trim());
        if (search) {
            search.classList.toggle("is-invalid", !ok);
        }
        if (error) {
            error.hidden = ok;
            error.classList.toggle("d-block", !ok);
        }
        return ok;
    }

    function validateLookups() {
        const categoryOk = lookupOk("category", "category_search", "category_error");
        const typeOk = lookupOk("product_type", "type_search", "type_error");
        const unitOk = lookupOk("unit", "unit_search", "unit_error");
        return categoryOk && typeOk && unitOk;
    }

    form.addEventListener("submit", function (event) {
        if (form.dataset.submitting === "1") {
            event.preventDefault();
            return;
        }
        form.classList.add("was-validated");
        const lookupsOk = validateLookups();
        if (!form.checkValidity() || !lookupsOk) {
            event.preventDefault();
            event.stopPropagation();
            if (alertBox) {
                alertBox.classList.remove("d-none");
                alertBox.textContent = "Please complete the required fields highlighted below.";
            }
            const firstInvalid = form.querySelector(".is-invalid, :invalid");
            if (firstInvalid && firstInvalid.focus) {
                firstInvalid.focus();
            }
            return;
        }
        form.dataset.submitting = "1";
        if (saveButton) {
            saveButton.disabled = true;
            saveButton.setAttribute("aria-busy", "true");
        }
    });
});

function previewProductImage(fileInput) {
    if (!fileInput.files || !fileInput.files[0]) {
        return;
    }
    const reader = new FileReader();
    reader.onload = function (e) {
        const preview = document.getElementById("previewImage");
        if (!preview) {
            return;
        }
        const html =
            '<img id="previewImage" src="' +
            e.target.result +
            '" class="img-thumbnail mb-3" alt="Product image preview" style="width:180px;height:180px;object-fit:cover;">';
        if (preview.tagName === "IMG") {
            preview.src = e.target.result;
        } else {
            preview.outerHTML = html;
        }
    };
    reader.readAsDataURL(fileInput.files[0]);
}
