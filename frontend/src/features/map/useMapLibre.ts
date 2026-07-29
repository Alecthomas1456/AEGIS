/**
 * MapLibre lifecycle in one place: create the map once, tear it down on
 * unmount (StrictMode mounts twice in development), and toggle the base layer
 * by visibility so overlays survive the switch.
 */
import maplibregl, { type Map as MapLibreMap } from "maplibre-gl";
import { useEffect, useRef, useState, type RefObject } from "react";
import {
  SATELLITE_LAYER_ID,
  STREETS_LAYER_ID,
  baseStyle,
  type BaseLayer,
} from "./mapStyles";
import "maplibre-gl/dist/maplibre-gl.css";

export interface UseMapLibreOptions {
  center: [number, number];
  zoom: number;
  layer: BaseLayer;
  /** False for a static preview: no drag, no scroll-zoom, no keyboard pan. */
  interactive?: boolean;
}

export interface UseMapLibreResult {
  /** Attach to the element the map should fill. */
  containerRef: RefObject<HTMLDivElement>;
  /** Null until the style has loaded. Re-rendered when it becomes ready. */
  map: MapLibreMap | null;
}

export function useMapLibre({
  center,
  zoom,
  layer,
  interactive = true,
}: UseMapLibreOptions): UseMapLibreResult {
  const containerRef = useRef<HTMLDivElement>(null);
  const mapRef = useRef<MapLibreMap | null>(null);
  const [map, setMap] = useState<MapLibreMap | null>(null);

  // Only the first values matter — later changes are applied imperatively by
  // the caller, so they are read from a ref to keep this effect mount-only.
  const initial = useRef({ center, zoom, layer, interactive });

  useEffect(() => {
    const container = containerRef.current;
    if (!container) return;

    const instance = new maplibregl.Map({
      container,
      style: baseStyle(initial.current.layer),
      center: initial.current.center,
      zoom: initial.current.zoom,
      interactive: initial.current.interactive,
      // Attribution is a licence condition for both tile providers. It stays
      // spelled out wherever there is room; on a phone it collapses to the
      // standard "i" disclosure rather than wrapping over the map.
      attributionControl: { compact: window.innerWidth < 560 },
      // Rotation adds nothing to a property map and makes the pin harder to
      // place accurately.
      pitchWithRotate: false,
      dragRotate: false,
    });
    instance.touchZoomRotate.disableRotation();
    if (initial.current.interactive) {
      instance.addControl(
        new maplibregl.NavigationControl({ showCompass: false }),
        "top-right",
      );
    }
    mapRef.current = instance;

    const onLoad = () => setMap(instance);
    instance.on("load", onLoad);

    return () => {
      instance.off("load", onLoad);
      setMap(null);
      mapRef.current = null;
      instance.remove();
    };
  }, []);

  useEffect(() => {
    if (!map) return;
    map.setLayoutProperty(
      STREETS_LAYER_ID,
      "visibility",
      layer === "streets" ? "visible" : "none",
    );
    map.setLayoutProperty(
      SATELLITE_LAYER_ID,
      "visibility",
      layer === "satellite" ? "visible" : "none",
    );
  }, [map, layer]);

  return { containerRef, map };
}

export default useMapLibre;
