const offers = document.getElementById("offers");
const total = document.getElementById("id_types-TOTAL_FORMS");
const blank = document.getElementById("blank-offer");

document.getElementById("add-offer").addEventListener("click", function () {
    const row = blank.innerHTML.replaceAll("__prefix__", total.value);
    offers.insertAdjacentHTML("beforeend", row);
    total.value = Number(total.value) + 1;
    offers.lastElementChild.querySelector("input").focus();
});
