/**
 * Find a page element by ID.
 *
 * @param {string} id - Element ID.
 * @returns {HTMLElement|null} The matching element or null.
 *
 * @example
 * $("start")
 */
const $ = (id) => document.getElementById(id);

const map = L.map("map", {
  zoomSnap: 0.1,
  minZoom: 3,
  maxZoom: 15,
  preferCanvas: true,
}).setView([38, -96], 4);
L.DomEvent.disableClickPropagation($("fit"));
map.attributionControl.setPrefix(false);
map.attributionControl.addAttribution(
  'US Census Bureau · Routing © <a href="https://www.openstreetmap.org/copyright">OpenStreetMap</a> via OSRM',
);
const base = L.layerGroup().addTo(map);
const labels = L.layerGroup().addTo(map);
const trip = L.layerGroup().addTo(map);
const leaders = L.layerGroup().addTo(map);

/**
 * Move overlapping pins apart and draw lines back to their locations.
 *
 * @returns {L.Point[]} Screen positions occupied by pins.
 */
function layoutPins() {
  leaders.clearLayers();
  const used = [];
  for (const pin of pins) {
    const origin = map.latLngToContainerPoint(pin.getLatLng());
    let pos = origin;
    for (let k = 0; k < 60 && used.some((p) => p.distanceTo(pos) < 34); k++) {
      const r = 36 * (1 + Math.floor(k / 6)),
        a = ((k % 6) * Math.PI) / 3;
      pos = origin.add([r * Math.cos(a), r * Math.sin(a)]);
      if (
        pos.x < 18 ||
        pos.y < 18 ||
        pos.x > map.getSize().x - 18 ||
        pos.y > map.getSize().y - 18
      )
        pos = origin;
    }
    // Save screen positions, e.g. [Point(120, 85), Point(156, 85)].
    used.push(pos);
    const offset = pos.subtract(origin);
    pin.getElement().firstElementChild.style.transform =
      "translate(" + offset.x + "px," + offset.y + "px)";
    if (offset.x || offset.y)
      L.polyline([pin.getLatLng(), map.containerPointToLatLng(pos)], {
        color: "#344f42",
        weight: 1.8,
        interactive: false,
      }).addTo(leaders);
  }
  return used;
}

/**
 * Convert API coordinates to Leaflet order.
 *
 * @param {number[]} xy - Longitude and latitude.
 * @returns {number[]} Latitude and longitude.
 *
 * @example
 * latlng([-96, 32]) // [32, -96]
 */
const latlng = (xy) => [xy[1], xy[0]];

let line,
  pins = [],
  atlas;

/**
 * Redraw city and state labels at the current zoom level.
 *
 * @returns {void}
 */
function labelMap() {
  if (!atlas) return;
  labels.clearLayers();
  const used = layoutPins();

  /**
   * Draw a label if there is space on the map.
   *
   * @param {number[]} point - Latitude and longitude.
   * @param {string} text - Label to display.
   * @param {string} style - CSS class for the label.
   * @returns {void}
   *
   * @example
   * add([32.78, -96.8], "Dallas", "town")
   */
  function add(point, text, style) {
    const p = map.latLngToContainerPoint(point);
    if (
      p.x < 30 ||
      p.x > map.getSize().x - 55 ||
      p.y < 20 ||
      p.y > map.getSize().y - 23
    )
      return;
    if (used.some((q) => Math.abs(p.x - q.x) < 89 && Math.abs(p.y - q.y) < 30))
      return;
    used.push(p);
    L.marker(point, {
      icon: L.divIcon({ className: style, html: text, iconSize: [50, 14] }),
      interactive: false,
      keyboard: false,
      zIndexOffset: -1000,
    }).addTo(labels);
  }

  if (map.getZoom() > 4.5)
    atlas.cities.forEach(([name, st, lat, lon]) =>
      add([lat, lon], name, "town"),
    );
  if (map.getZoom() < 8)
    atlas.states.forEach(([code, center]) =>
      add(latlng(center), code, "maplabel"),
    );
}

// Load the local map once. The atlas contains states, roads and cities.
const loaded = fetch("/static/atlas.json")
  .then((r) => r.json())
  .then((data) => {
    atlas = data;
    for (const [code, center, polygon] of atlas.states) {
      L.polygon(
        L.GeoJSON.coordsToLatLngs(
          polygon,
          typeof polygon[0][0][0] === "number" ? 1 : 2,
        ),
        {
          weight: 1,
          color: "#afc0b6",
          fillColor: "#e9efe6",
          fillOpacity: 1,
          interactive: false,
        },
      ).addTo(base);
    }
    L.polyline(
      atlas.roads.map((road) => road.map(latlng)),
      { color: "#fff", weight: 1.8, opacity: 0.93, interactive: false },
    ).addTo(base);
    labelMap();
  })
  .catch(() => {
    $("map").style.background = "#e4eee6";
  });
map.on("zoomend moveend", labelMap);

/**
 * Fit the current route in the map window if a route is loaded.
 *
 * @returns {void}
 */
function fit() {
  if (line)
    map.fitBounds(line.getBounds(), {
      paddingTopLeft: [45, 78],
      paddingBottomRight: [45, 48],
      maxZoom: 12,
      animate: false,
    });
}
$("fit").onclick = fit;

/**
 * Add a pin to the trip.
 *
 * @param {number[]} pt - Longitude and latitude.
 * @param {string|number} title - Pin letter or stop number.
 * @param {string} text - Popup description.
 * @param {boolean} [endpoint=false] - Set to true for the start or finish.
 * @returns {L.Marker} The new pin.
 *
 * @example
 * marker([-96.8, 32.78], 1, "Dallas")
 */
function marker(pt, title, text, endpoint = false) {
  const icon = L.divIcon({
    className: "",
    iconSize: [31, 31],
    html:
      '<div class="pin ' + (endpoint ? "end" : "") + '">' + title + "</div>",
  });
  const popup = document.createElement("div");
  popup.textContent = text;
  const m = L.marker(latlng(pt), { icon, title: text, alt: text })
    .bindPopup(popup)
    .addTo(trip);
  // Keep the markers in drawing order, e.g. [start, finish, stop1, stop2].
  pins.push(m);
  return m;
}

/**
 * Format a dollar amount for display.
 *
 * @param {number} x - Amount in US dollars.
 * @returns {string} Amount with a dollar sign and two decimal places.
 *
 * @example
 * money(133.7) // "$133.70"
 */
const money = (x) =>
  x.toLocaleString("en-US", { style: "currency", currency: "USD" });

/**
 * Draw the route and show one receipt per fuel stop.
 *
 * @param {object} d - Trip plan returned by the API.
 * @param {string} start - Starting location.
 * @param {string} finish - Destination.
 * @returns {void}
 *
 * @example
 * render(plan, "Dallas, TX", "Chicago, IL")
 */
function render(d, start, finish) {
  const coords = d.geometry.coordinates;
  line = L.polyline(coords.map(latlng), {
    color: "white",
    weight: 8,
    interactive: false,
  }).addTo(trip);
  L.polyline(coords.map(latlng), {
    color: "#00735d",
    weight: 4.5,
    interactive: false,
  }).addTo(trip);
  marker(coords[0], "A", start, true);
  marker(coords.at(-1), "B", finish, true);

  $("source").textContent =
    d.source === "recorded_osrm" ? "Recorded example" :
      twoStopLimit ? "Up to 2 stops" : "Live route";
  $("amount").textContent = money(d.total_cost_usd);
  $("miles").textContent =
    d.distance_miles.toLocaleString("en-US", { maximumFractionDigits: 1 }) +
    " mi";
  $("fuel").textContent = d.purchased_gallons.toFixed(2) + " gal";
  $("count").textContent = d.stops.length;
  $("stops").replaceChildren();
  if (!d.stops.length)
    $("stops").textContent = "You have enough fuel to reach your destination.";

  // The first saved stop includes {city: "Caddo Mills", gallons: 4.23978, cost_usd: 11.87}.
  d.stops.forEach((s, i) => {
    const item = document.createElement("button");
    item.type = "button";
    item.className = "stop";
    item.innerHTML =
      '<span class="num"></span><span class="detail"><span class="row"><b></b><b></b></span><small></small><small class="receipt"></small></span>';
    item.querySelector(".num").textContent = i + 1;
    const town = s.city + ", " + s.state;
    item.querySelector("b").textContent = town;
    item.querySelector("b:last-child").textContent = money(s.cost_usd);
    item.querySelector("small").textContent = s.name + " · " + s.address;
    item.querySelector(".receipt").textContent =
      "Mile " +
      s.mile.toFixed(1) +
      " · " +
      s.gallons.toFixed(2) +
      " gal at $" +
      s.price_per_gallon.toFixed(3) +
      "/gal";
    const m = marker(
      s.route_point,
      i + 1,
      town +
        " · " +
        s.name +
        " · " +
        s.gallons.toFixed(2) +
        " gal · " +
        money(s.cost_usd),
    );

    // Clicking a receipt opens the matching pin and highlights the receipt.
    item.onclick = () => {
      if (innerWidth <= 760) $("map").scrollIntoView({ block: "center" });
      map.setView(m.getLatLng(), Math.max(8, map.getZoom()), {
        animate: false,
      });
      m.openPopup();
    };
    m.on("popupopen", () => item.classList.add("active"));
    m.on("popupclose", () => item.classList.remove("active"));
    $("stops").append(item);
  });

  $("results").hidden = false;
  fit();
  labelMap();
}

let serial = 0;

/**
 * Request a trip and display the newest result or error.
 *
 * @param {boolean} example - Use true for the saved trip or false for the form.
 * @returns {Promise<void>} Resolves after the request is handled.
 *
 * @example
 * await requestRoute(true) // GET /api/example/
 */
async function requestRoute(example) {

  // Only the newest request may update the page if responses arrive out of order.
  const current = ++serial;
  if (example) {
    $("start").value = "Dallas, TX";
    $("finish").value = "Chicago, IL";
  }
  const start = $("start").value.trim(),
    finish = $("finish").value.trim();

  const query = new URLSearchParams({ start, finish });
  const endpoint = twoStopLimit ? "/api/route/two-stops/" : "/api/route/";
  const path = example ? "/api/example/" : endpoint + "?" + query;
  if (twoStopLimit && !example) query.set("max_stops", "2");

  $("plan").disabled = true;
  $("plan").textContent = "Planning…";
  $("status").hidden = true;
  $("results").hidden = true;
  $("api").hidden = true;
  trip.clearLayers();
  leaders.clearLayers();
  pins = [];
  line = null;

  try {
    const r = await fetch(path);
    const data = await r.json();
    await loaded;
    if (current !== serial) return;
    if (!r.ok) throw Error(data.message || "Unable to plan this trip.");
    render(data, start, finish);
    $("api").href = path;
    $("api").hidden = false;
    history.replaceState({}, "", example ? "?example=1" : "?" + query);
  } catch (e) {
    if (current === serial) {
      $("status").textContent = e.message;
      $("status").hidden = false;
    }
  } finally {
    if (current === serial) {
      $("plan").disabled = false;
      $("plan").textContent = "Plan route  →";
    }
  }
}

// Swap the form values without requesting a new trip.
$("swap").onclick = () => {
  [$("start").value, $("finish").value] = [$("finish").value, $("start").value];
};

// Load the saved Dallas to Chicago trip.
$("demo").onclick = () => requestRoute(true);

// Submit the current fields without reloading the page.
document.querySelector("form").onsubmit = (e) => {
  e.preventDefault();
  requestRoute(false);
};

// A shared link restores the trip. A plain page visit loads the example.
const q = new URLSearchParams(location.search);
const twoStopLimit = q.get("max_stops") === "2";
if (q.has("start") && q.has("finish")) {
  $("start").value = q.get("start");
  $("finish").value = q.get("finish");
  requestRoute(false);
} else requestRoute(true);
