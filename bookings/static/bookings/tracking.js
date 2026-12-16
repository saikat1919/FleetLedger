const bookings = document.querySelector("[data-live-bookings]");
const warning = document.getElementById("tracking-warning");
let refreshing = false;

function versions(container) {
    return Array.from(container.querySelectorAll("[data-version]"), item => item.dataset.version).join("|");
}

async function refreshBookings() {
    if (refreshing || document.hidden) return;
    refreshing = true;
    try {
        const response = await fetch(window.location.href, {cache: "no-store"});
        if (response.redirected) {
            window.location.reload();
            return;
        }
        if (!response.ok) throw new Error("Unable to load bookings");
        const page = new DOMParser().parseFromString(await response.text(), "text/html");
        const updated = page.querySelector("[data-live-bookings]");
        if (!updated) throw new Error("Booking details unavailable");
        warning.hidden = true;
        // The inbox can change even when this booking has no new updates.
        for (const selector of ["[data-notice-count]", "[data-notice-preview]"]) {
            const current = document.querySelector(selector);
            const next = page.querySelector(selector);
            if (current && next && current.textContent !== next.textContent) {
                current.replaceChildren(...next.childNodes);
            }
        }
        if (versions(updated) !== versions(bookings)) {
            if (bookings.querySelector("details[open]")) {
                warning.textContent = "Your booking changed. Close the open form to load the latest details.";
                warning.hidden = false;
                return;
            }
            bookings.replaceChildren(...updated.childNodes);
        }
    } catch {
        warning.textContent = "Updates are temporarily unavailable. Refresh to check the latest status.";
        warning.hidden = false;
    } finally {
        refreshing = false;
    }
}

setInterval(refreshBookings, 15000);
document.addEventListener("visibilitychange", refreshBookings);
