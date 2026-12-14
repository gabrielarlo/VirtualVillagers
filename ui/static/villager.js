"use strict";

// Shared villager identity for every page: a villager's color is the same one
// their map dot uses, looked up by name from the roster the page already has.
const VVVillager = (() => {
  const esc = (value) => String(value ?? "").replace(/[&<>"']/g, (c) => ({
    "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;",
  }[c]));
  const HEX = /^#[0-9a-fA-F]{6}$/;

  function colorOf(name, roster) {
    const villager = (roster || []).find((v) => v && v.name === name);
    const color = villager && villager.color;
    return HEX.test(color || "") ? color : "";
  }

  // The name in the dot color, as markup for an innerHTML template.
  function label(name, roster, tag = "span") {
    const color = colorOf(name, roster);
    return `<${tag} class="villager-name"${color ? ` style="color:${color}"` : ""}>${esc(name)}</${tag}>`;
  }

  return { colorOf, label };
})();
