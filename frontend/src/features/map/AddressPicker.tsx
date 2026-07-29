/**
 * Search for the house, then drag the pin onto it.
 *
 * Used by onboarding step 4 and by the map page's empty state, so it owns no
 * persistence: it reports the chosen location and the caller decides what to
 * do with it.
 */
import { MagnifyingGlass, MapPin } from "@phosphor-icons/react";
import maplibregl, { type Marker } from "maplibre-gl";
import { useEffect, useMemo, useRef, useState } from "react";
import { Button, Segmented, Spinner, TextField } from "../../design/primitives";
import {
  GeocodeError,
  formatCoords,
  geocode,
  reverseGeocode,
  type GeocodeResult,
} from "./geocode";
import type { BaseLayer } from "./mapStyles";
import { useMapLibre } from "./useMapLibre";
import "./map.css";

/** A confirmed place: what the user typed it as, and where it is. */
export interface PickedLocation {
  address: string;
  lat: number;
  lon: number;
}

export interface AddressPickerProps {
  value: PickedLocation | null;
  onChange: (value: PickedLocation) => void;
  /** Map height in CSS pixels. Defaults to 320. */
  height?: number;
}

/** Centre of the map before anything is picked: the whole world, no lie. */
const WORLD_CENTER: [number, number] = [0, 20];
const WORLD_ZOOM = 1.4;
const PLACE_ZOOM = 17;

type SearchState =
  | { kind: "idle" }
  | { kind: "searching" }
  | { kind: "results"; results: GeocodeResult[] }
  | { kind: "empty" }
  | { kind: "error"; message: string };

const IDLE: SearchState = { kind: "idle" };
/** Below this, a query is too vague to spend one of our rate-limited calls. */
const MIN_QUERY = 3;

export function AddressPicker({
  value,
  onChange,
  height = 320,
}: AddressPickerProps) {
  const [layer, setLayer] = useState<BaseLayer>("streets");
  const [query, setQuery] = useState("");
  const [fetched, setFetched] = useState<SearchState>(IDLE);
  const [refining, setRefining] = useState(false);

  const tooShort = query.trim().length < MIN_QUERY;
  // A query below the threshold shows nothing at all, whatever the last
  // completed search left behind.
  const state: SearchState = tooShort ? IDLE : fetched;

  const start = useMemo<[number, number]>(
    () => (value ? [value.lon, value.lat] : WORLD_CENTER),
    // Only the first value seeds the map; later moves are imperative.
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [],
  );

  const { containerRef, map } = useMapLibre({
    center: start,
    zoom: value ? PLACE_ZOOM : WORLD_ZOOM,
    layer,
  });

  const markerRef = useRef<Marker | null>(null);
  const onChangeRef = useRef(onChange);
  const valueRef = useRef(value);
  useEffect(() => {
    onChangeRef.current = onChange;
    valueRef.current = value;
  });

  // Debounced search. Every keystroke aborts the previous request, and the
  // shared scheduler in geocode.ts holds us to one call a second.
  useEffect(() => {
    const q = query.trim();
    if (q.length < MIN_QUERY) return;

    const controller = new AbortController();
    let cancelled = false;

    const timer = window.setTimeout(() => {
      setFetched({ kind: "searching" });
      geocode(q, controller.signal)
        .then((results) => {
          if (cancelled) return;
          setFetched(
            results.length ? { kind: "results", results } : { kind: "empty" },
          );
        })
        .catch((err: unknown) => {
          if (cancelled || (err instanceof DOMException && err.name === "AbortError")) {
            return;
          }
          setFetched({
            kind: "error",
            message:
              err instanceof GeocodeError
                ? err.message
                : "Address search failed. Try again in a moment.",
          });
        });
    }, 550);

    return () => {
      cancelled = true;
      controller.abort();
      window.clearTimeout(timer);
    };
  }, [query]);

  // The draggable pin. Created once the style is up, then moved imperatively.
  useEffect(() => {
    if (!map) return;
    const el = document.createElement("div");
    el.className = "geo-pin";
    el.setAttribute("role", "img");
    el.setAttribute("aria-label", "Home location");

    const marker = new maplibregl.Marker({ element: el, draggable: true, anchor: "bottom" });
    markerRef.current = marker;

    const onDragEnd = () => {
      const { lat, lng } = marker.getLngLat();
      const current = valueRef.current;
      onChangeRef.current({
        address: current?.address ?? "",
        lat,
        lon: lng,
      });
      setRefining(true);
      reverseGeocode(lat, lng)
        .then((label) => {
          if (label) onChangeRef.current({ address: label, lat, lon: lng });
        })
        .catch(() => {
          // Keep the previous label: a failed lookup must not blank an
          // address the user already confirmed.
        })
        .finally(() => setRefining(false));
    };
    marker.on("dragend", onDragEnd);

    return () => {
      marker.off("dragend", onDragEnd);
      marker.remove();
      markerRef.current = null;
    };
  }, [map]);

  // Keep the pin and the camera in step with the chosen value.
  useEffect(() => {
    const marker = markerRef.current;
    if (!map || !marker) return;
    if (!value) {
      marker.remove();
      return;
    }
    marker.setLngLat([value.lon, value.lat]).addTo(map);
  }, [map, value]);

  function choose(result: GeocodeResult) {
    onChange({ address: result.label, lat: result.lat, lon: result.lon });
    setFetched(IDLE);
    setQuery("");
    map?.flyTo({ center: [result.lon, result.lat], zoom: PLACE_ZOOM, duration: 700 });
  }

  return (
    <div className="geo-picker">
      <TextField
        label="Search for your address"
        description="Street and town is usually enough. Search runs on OpenStreetMap."
        value={query}
        onChange={(e) => setQuery(e.target.value)}
        placeholder="12 Elm Street, Portland"
        autoComplete="off"
        spellCheck={false}
      />

      <div className="geo-results" aria-live="polite">
        {state.kind === "searching" ? (
          <p className="geo-results__note t-caption">
            <Spinner size={13} /> Searching OpenStreetMap
          </p>
        ) : null}
        {state.kind === "empty" ? (
          <p className="geo-results__note t-caption">
            Nothing matched that. Try the street and town without a unit number.
          </p>
        ) : null}
        {state.kind === "error" ? (
          <p className="geo-results__note geo-results__note--error t-caption" role="alert">
            {state.message}
          </p>
        ) : null}
        {state.kind === "results" ? (
          <ul className="geo-results__list">
            {state.results.map((result) => (
              <li key={result.id}>
                <button
                  type="button"
                  className="geo-result"
                  onClick={() => choose(result)}
                >
                  <MagnifyingGlass size={16} aria-hidden="true" />
                  <span className="geo-result__text">
                    <span className="t-label">{result.primary}</span>
                    {result.secondary ? (
                      <span className="t-caption geo-result__sub">
                        {result.secondary}
                      </span>
                    ) : null}
                  </span>
                </button>
              </li>
            ))}
          </ul>
        ) : null}
      </div>

      <div className="geo-map" style={{ height }}>
        <div className="geo-map__canvas" ref={containerRef} />
        <div className="geo-map__controls">
          <Segmented
            ariaLabel="Base map"
            value={layer}
            onChange={setLayer}
            options={[
              { value: "streets", label: "Streets" },
              { value: "satellite", label: "Satellite" },
            ]}
          />
        </div>
        {!value ? (
          <div className="geo-map__hint">
            <p className="t-caption">Pick a search result to drop the pin.</p>
          </div>
        ) : null}
      </div>

      <div className="geo-picked">
        {value ? (
          <>
            <MapPin size={18} aria-hidden="true" className="geo-picked__icon" />
            <div className="geo-picked__text">
              <p className="t-label">{value.address || "Pin placed"}</p>
              <p className="t-caption geo-picked__coords tabular">
                {formatCoords(value.lat, value.lon)}
                {refining ? " · looking up the address" : ""}
              </p>
            </div>
            <Button
              size="sm"
              onClick={() =>
                map?.flyTo({
                  center: [value.lon, value.lat],
                  zoom: PLACE_ZOOM,
                  duration: 500,
                })
              }
            >
              Recentre
            </Button>
          </>
        ) : (
          <p className="t-caption geo-picked__coords">
            No location set yet. Drag the pin after searching to fine-tune it.
          </p>
        )}
      </div>
    </div>
  );
}

export default AddressPicker;
