const scan = document.getElementById("scan");
const photo = document.getElementById("photo");
const crop = document.getElementById("crop");
const canvas = crop.querySelector("canvas");
const edges = [...crop.querySelectorAll("input")];
const statusText = document.getElementById("photo-status");
const read = document.getElementById("read");
let image;
let cropped;
let revision = 0;

function preview() {
    const current = ++revision;
    const [left, top, right, bottom] = edges.map(edge => Number(edge.value) / 100);
    read.disabled = true;
    cropped = null;
    statusText.textContent = "";
    const width = Math.round(image.naturalWidth * (1 - left - right));
    const height = Math.round(image.naturalHeight * (1 - top - bottom));
    if (width < 1 || height < 1) {
        statusText.textContent = "Reduce the crop to leave part of the image visible.";
        return;
    }
    const scale = Math.min(1, 2400 / Math.max(width, height));
    canvas.width = Math.max(1, Math.round(width * scale));
    canvas.height = Math.max(1, Math.round(height * scale));
    canvas.getContext("2d").drawImage(image, left * image.naturalWidth, top * image.naturalHeight,
        width, height, 0, 0, canvas.width, canvas.height);
    if (!left && !top && !right && !bottom) {
        read.disabled = false;
        return;
    }
    canvas.toBlob(blob => {
        if (current !== revision) return;
        cropped = blob;
        read.disabled = !blob;
    }, "image/jpeg", 0.94);
}

read.disabled = true;
photo.addEventListener("change", () => {
    revision++;
    if (image) {
        image.onload = image.onerror = null;
        URL.revokeObjectURL(image.src);
    }
    crop.hidden = true;
    read.disabled = true;
    cropped = null;
    const file = photo.files[0];
    if (!file) return;
    if (!["image/jpeg", "image/png"].includes(file.type) || file.size > Number(scan.dataset.limit) * 1024 * 1024) {
        statusText.textContent = "Check the file type and size, or enter the expense manually.";
        return;
    }
    image = new Image();
    image.onload = () => {
        URL.revokeObjectURL(image.src);
        edges.forEach(edge => edge.value = 0);
        crop.hidden = false;
        preview();
    };
    image.onerror = () => {
        URL.revokeObjectURL(image.src);
        statusText.textContent = "Cannot preview this image. Choose another photo.";
    };
    image.src = URL.createObjectURL(file);
});
crop.addEventListener("input", preview);
photo.form.addEventListener("formdata", event => {
    if (event.formData.get("action") !== "scan") {
        event.formData.delete("image");
    } else if (cropped) {
        event.formData.set("image", cropped, "receipt.jpg");
    }
});
