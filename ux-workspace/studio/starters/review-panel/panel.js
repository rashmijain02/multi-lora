// Review panel starter: counts checked items. No network access, no storage.
"use strict";

document.addEventListener("DOMContentLoaded", () => {
  const boxes = Array.from(document.querySelectorAll(".item-check"));
  const progress = document.getElementById("review-progress");
  const update = () => {
    const done = boxes.filter((box) => box.checked).length;
    progress.textContent = `${done} of ${boxes.length} checked`;
  };
  boxes.forEach((box) => box.addEventListener("change", update));
  update();
});
