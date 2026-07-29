/**
 * The two base layers, as one MapLibre style.
 *
 * Both raster sources live in the style at once and switching toggles layer
 * visibility rather than calling `setStyle`. That keeps every overlay we add
 * (home pin, camera cones) alive across a toggle, and it lets MapLibre's
 * attribution control show the credit for whichever layer is actually on.
 *
 * Attribution is a licence condition for both providers, not decoration.
 * Do not remove it.
 */
import type { StyleSpecification } from "maplibre-gl";

export type BaseLayer = "streets" | "satellite";

export const OSM_ATTRIBUTION =
  '© <a href="https://www.openstreetmap.org/copyright" target="_blank" rel="noreferrer noopener">OpenStreetMap</a> contributors';

export const ESRI_ATTRIBUTION =
  'Imagery © <a href="https://www.esri.com" target="_blank" rel="noreferrer noopener">Esri</a>, Maxar, Earthstar Geographics and the GIS user community';

/** Plain-text credit, for places that cannot render the control's markup. */
export const ATTRIBUTION_TEXT: Record<BaseLayer, string> = {
  streets: "© OpenStreetMap contributors",
  satellite: "Imagery © Esri, Maxar, Earthstar Geographics",
};

export const STREETS_LAYER_ID = "base-streets";
export const SATELLITE_LAYER_ID = "base-satellite";

export function baseStyle(active: BaseLayer): StyleSpecification {
  return {
    version: 8,
    sources: {
      "osm-raster": {
        type: "raster",
        tiles: ["https://tile.openstreetmap.org/{z}/{x}/{y}.png"],
        tileSize: 256,
        maxzoom: 19,
        attribution: OSM_ATTRIBUTION,
      },
      "esri-raster": {
        type: "raster",
        tiles: [
          "https://server.arcgisonline.com/ArcGIS/rest/services/World_Imagery/MapServer/tile/{z}/{y}/{x}",
        ],
        tileSize: 256,
        maxzoom: 19,
        attribution: ESRI_ATTRIBUTION,
      },
    },
    layers: [
      {
        id: STREETS_LAYER_ID,
        type: "raster",
        source: "osm-raster",
        layout: { visibility: active === "streets" ? "visible" : "none" },
      },
      {
        id: SATELLITE_LAYER_ID,
        type: "raster",
        source: "esri-raster",
        layout: { visibility: active === "satellite" ? "visible" : "none" },
      },
    ],
  };
}
