// Shared relative event times: "~1 hour ago", always from the largest unit.
window.VVTime = {
  relative(minutes) {
    const m = Math.floor(Math.max(0, Number(minutes) || 0));
    if (m < 1) return "just now";
    if (m < 60) return `~${m} minute${m === 1 ? "" : "s"} ago`;
    const h = Math.floor(m / 60);
    if (h < 24) return `~${h} hour${h === 1 ? "" : "s"} ago`;
    const d = Math.floor(h / 24);
    return `~${d} day${d === 1 ? "" : "s"} ago`;
  },
};
