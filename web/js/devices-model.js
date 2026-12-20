// The media window's playback-device menu: turns the `jarvis/sys/spotify_devices` answer into rows (pure, so it can be tested under node).
const KIND = { computer: "Computer", smartphone: "Phone", speaker: "Speaker", tv: "TV", castaudio: "Cast", castvideo: "Cast", avr: "Receiver", stb: "Set-top box", gameconsole: "Console", automobile: "Car" };

/** `{devices, error}` -> `{rows: [{id, name, kind, active}], note}`; the active device first, then by name. `note` is what the menu says when there is nothing to pick. */
export function deviceMenu(answer) {
  const list = Array.isArray(answer && answer.devices) ? answer.devices : [];
  const rows = list.filter((d) => d && d.id).map((d) => ({
    id: d.id, name: d.name || "Unknown device", kind: KIND[String(d.type || "").toLowerCase()] || "", active: !!d.is_active,
  })).sort((a, b) => (b.active - a.active) || a.name.localeCompare(b.name));
  const note = rows.length ? "" : (answer && answer.error ? "Spotify did not answer." : "No devices found. Open Spotify on one first.");
  return { rows, note };
}
