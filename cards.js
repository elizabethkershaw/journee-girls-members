/*
 * Expand / collapse member cards whose bio is cut off.
 *
 * Progressive enhancement only: every bio is already in the static HTML
 * (good for SEO). This script just adds a "Read more" button to cards whose
 * bio is visually clamped, and lets visitors click/tap the card (or the
 * button) to show the full bio. Click again to collapse.
 *
 * Lives outside index.html so Notion syncs / build.py never overwrite it.
 */
(function () {
  "use strict";

  var cards = Array.prototype.slice.call(
    document.querySelectorAll(".member-card:not(.cta-card)")
  );
  var checks = [];

  cards.forEach(function (card, i) {
    var bio = card.querySelector(".member-bio");
    if (!bio) return;
    if (!bio.id) bio.id = "member-bio-" + (i + 1);

    var name = card.querySelector(".member-name");
    var who = name ? name.textContent.trim() : "";

    var btn = document.createElement("button");
    btn.type = "button";
    btn.className = "member-more";
    btn.setAttribute("aria-controls", bio.id);
    bio.insertAdjacentElement("afterend", btn);

    var content = card.querySelector(".member-content") || bio.parentNode;

    // Collapsed: decide whether anything is cut off, and if so shorten the
    // bio by just enough lines that the "Read more" button fits below it.
    function measure() {
      bio.style.webkitLineClamp = "";
      btn.classList.remove("member-more--hidden");
      card.classList.remove("is-expandable");
      var cut =
        bio.scrollHeight - bio.clientHeight > 1 ||
        content.scrollHeight - content.clientHeight > 1;
      if (!cut) return;
      card.classList.add("is-expandable");
      var cs = getComputedStyle(bio);
      var lh = parseFloat(cs.lineHeight) || parseFloat(cs.fontSize) * 1.45;
      var btnSpace = btn.offsetHeight + (parseFloat(getComputedStyle(btn).marginTop) || 0);
      var avail = content.getBoundingClientRect().bottom - bio.getBoundingClientRect().top - btnSpace;
      if (avail < lh) {
        // Very narrow screens with lots of links: no room under the bio.
        // Tapping the card still expands it; the button stays reachable for
        // keyboard and screen-reader users but is visually hidden so it
        // doesn't push the title out of view.
        btn.classList.add("member-more--hidden");
        return;
      }
      var cssLines = parseInt(cs.webkitLineClamp, 10) || 99;
      var lines = Math.max(1, Math.min(cssLines, Math.floor(avail / lh)));
      if (lines < cssLines) bio.style.webkitLineClamp = String(lines);
    }

    function setOpen(open) {
      card.classList.toggle("is-expanded", open);
      if (open) bio.style.webkitLineClamp = "";
      btn.setAttribute("aria-expanded", String(open));
      btn.textContent = open ? "Show less" : "Read more";
      btn.setAttribute(
        "aria-label",
        (open ? "Show less of " : "Read more about ") + (who || "this member")
      );
      if (!open) measure();
    }
    card.classList.remove("is-expanded");
    btn.setAttribute("aria-expanded", "false");
    btn.textContent = "Read more";
    btn.setAttribute("aria-label", "Read more about " + (who || "this member"));

    btn.addEventListener("click", function (e) {
      e.stopPropagation();
      setOpen(!card.classList.contains("is-expanded"));
    });

    // Clicking/tapping anywhere else on the card toggles it too, except on
    // links (they should still open) or while the visitor is selecting text.
    card.addEventListener("click", function (e) {
      if (!card.classList.contains("is-expandable")) return;
      if (e.target.closest("a, button")) return;
      var sel = window.getSelection ? String(window.getSelection()) : "";
      if (sel) return;
      setOpen(!card.classList.contains("is-expanded"));
    });

    checks.push(function () {
      // Only re-measure collapsed cards; an open card stays expandable.
      if (!card.classList.contains("is-expanded")) measure();
    });
  });

  function checkAll() {
    checks.forEach(function (fn) { fn(); });
  }

  checkAll();
  if (document.fonts && document.fonts.ready) {
    document.fonts.ready.then(checkAll);
  }
  window.addEventListener("load", checkAll);

  var timer;
  window.addEventListener("resize", function () {
    clearTimeout(timer);
    timer = setTimeout(checkAll, 150);
  });
})();
