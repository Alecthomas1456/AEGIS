/**
 * The property on a real map: where the house is, and which way the outdoor
 * cameras are looking.
 *
 * Camera positions come from the world config, which is measured in metres
 * from the house rather than in coordinates — so the page says out loud that
 * the pin is the origin and +Z is north.
 */
import { ArrowSquareOut, MapPinLine, VideoCamera } from "@phosphor-icons/react";
import maplibregl, { type Map as MapLibreMap, type Marker } from "maplibre-gl";
import { useCallback, useEffect, useRef, useState } from "react";
import { Button, Empty, Modal, Segmented, Skeleton } from "../../design/primitives";
import { useAegisStore } from "../../store/useAegisStore";
import type { CameraSpec, WorldConfig } from "../../world/types";
import { apiGet, errorMessage } from "../auth/api";
import {
  cachedPreferences,
  preferencesFrom,
  savePreferences,
  type HomePreferences,
} from "../settings/preferences";
import type { SettingsResponse } from "../settings/types";
import { AddressPicker, type PickedLocation } from "./AddressPicker";
import { cameraLatLon, fovCone, isExterior, isUnplaced, type LatLon } from "./geometry";
import type { BaseLayer } from "./mapStyles";
import { useMapLibre } from "./useMapLibre";
import "./map.css";

const CONE_SOURCE = "aegis-camera-cones";
const CONE_FILL = "aegis-camera-cones-fill";
const CONE_LINE = "aegis-camera-cones-line";
const CONE_RANGE_M = 15;

export interface GeoMapProps {
  /** Opens the full setup flow at the address step, when the app wires one. */
  onOpenSetup?: () => void;
}

/** Read a design token. Returns "" when tokens.css has not loaded. */
function token(name: string): string {
  if (typeof window === "undefined") return "";
  return getComputedStyle(document.documentElement).getPropertyValue(name).trim();
}

type Load = "loading" | "ready" | "error";

export function GeoMap({ onOpenSetup }: GeoMapProps) {
  const storeWorld = useAegisStore((s) => s.worldConfig);
  const [fetchedWorld, setFetchedWorld] = useState<WorldConfig | null>(null);
  const [prefs, setPrefs] = useState<HomePreferences>(() => cachedPreferences());
  const [load, setLoad] = useState<Load>("loading");
  const [error, setError] = useState<string | null>(null);
  const [layer, setLayer] = useState<BaseLayer>("satellite");
  const [editing, setEditing] = useState(false);
  const [draft, setDraft] = useState<PickedLocation | null>(null);
  const [saving, setSaving] = useState(false);
  const [reloadKey, setReloadKey] = useState(0);

  // The socket keeps the store's copy fresh; the fetch is only the first read.
  const world = storeWorld ?? fetchedWorld;

  useEffect(() => {
    let cancelled = false;
    const controller = new AbortController();

    void (async () => {
      try {
        const [settings, cfg] = await Promise.all([
          apiGet<SettingsResponse>("/api/settings", controller.signal),
          apiGet<WorldConfig>("/api/world/config", controller.signal),
        ]);
        if (cancelled) return;
        setPrefs(preferencesFrom(settings.runtime).prefs);
        setFetchedWorld(cfg);
        setError(null);
        setLoad("ready");
      } catch (err) {
        if (cancelled || (err instanceof DOMException && err.name === "AbortError")) {
          return;
        }
        setError(errorMessage(err));
        setLoad("error");
      }
    })();

    return () => {
      cancelled = true;
      controller.abort();
    };
  }, [reloadKey]);

  const refresh = useCallback(() => {
    setLoad("loading");
    setError(null);
    setReloadKey((n) => n + 1);
  }, []);

  const home: LatLon | null =
    prefs.lat !== null && prefs.lon !== null
      ? { lat: prefs.lat, lon: prefs.lon }
      : null;

  const exteriorCameras = (world?.cameras ?? []).filter(isExterior);

  async function saveDraft() {
    if (!draft) return;
    setSaving(true);
    try {
      const result = await savePreferences({
        address: draft.address,
        lat: draft.lat,
        lon: draft.lon,
      });
      setPrefs(result.prefs);
      setEditing(false);
    } finally {
      setSaving(false);
    }
  }

  if (load === "loading" && !home) {
    return (
      <div className="geo-page">
        <Skeleton height={420} radius="var(--r-xl)" />
      </div>
    );
  }

  if (load === "error" && !home) {
    return (
      <div className="geo-page">
        <Empty
          icon={<MapPinLine size={22} />}
          title="The map could not load"
          description={error ?? "AEGIS did not answer."}
          action={<Button onClick={refresh}>Try again</Button>}
        />
      </div>
    );
  }

  if (!home) {
    return (
      <div className="geo-page">
        <Empty
          icon={<MapPinLine size={22} />}
          title="No address set yet"
          description="AEGIS needs to know where the house is before it can draw the property, place exterior cameras or judge what counts as the perimeter."
          action={
            <div className="geo-empty__actions">
              <Button variant="primary" onClick={() => setEditing(true)}>
                Set the address
              </Button>
              {onOpenSetup ? (
                <Button
                  variant="ghost"
                  iconRight={<ArrowSquareOut size={16} />}
                  onClick={onOpenSetup}
                >
                  Open setup
                </Button>
              ) : null}
            </div>
          }
        />
        <AddressModal
          open={editing}
          draft={draft}
          saving={saving}
          onDraft={setDraft}
          onClose={() => setEditing(false)}
          onSave={() => void saveDraft()}
        />
      </div>
    );
  }

  return (
    <div className="geo-page">
      <div className="geo-stage">
        <PropertyMap
          home={home}
          layer={layer}
          cameras={exteriorCameras}
          label={prefs.address}
        />
        <div className="geo-stage__controls">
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
        <div className="geo-stage__address glass">
          <MapPinLine size={16} aria-hidden="true" />
          <span className="t-label">{prefs.address || "Home"}</span>
        </div>
      </div>

      <div className="geo-below">
        <section className="geo-panel">
          <h2 className="t-title-3">Exterior cameras</h2>
          {exteriorCameras.length === 0 ? (
            <p className="t-caption geo-muted">
              No camera is marked as outside yet. Set a camera’s placement to
              outside and it will appear here.
            </p>
          ) : (
            <>
              <ul className="geo-camlist">
                {exteriorCameras.map((cam) => (
                  <li key={cam.cam_id} className="geo-camlist__item">
                    <VideoCamera size={16} aria-hidden="true" />
                    <span className="t-label">{cam.name || cam.cam_id}</span>
                    <span className="t-caption geo-muted">
                      {cam.zone || "no zone"} ·{" "}
                      {isUnplaced(cam) ? "on the house pin" : `${Math.round(cam.fov_h)}° view`}
                    </span>
                  </li>
                ))}
              </ul>
              <p className="t-caption geo-muted">
                Positions come from your world layout, with the home pin as the
                origin and +Z as north. The cone shows each camera’s field
                of view at an indicative {CONE_RANGE_M} m.
                {exteriorCameras.every(isUnplaced)
                  ? " None of these have been placed yet, so they all sit on the pin."
                  : ""}
              </p>
            </>
          )}
        </section>

        <section className="geo-panel">
          <h2 className="t-title-3">Location</h2>
          <p className="t-body">{prefs.address || "Set from coordinates only"}</p>
          <p className="t-caption geo-muted tabular">
            {home.lat.toFixed(6)}, {home.lon.toFixed(6)}
          </p>
          <div>
            <Button
              size="sm"
              onClick={() => {
                setDraft({ address: prefs.address, lat: home.lat, lon: home.lon });
                setEditing(true);
              }}
            >
              Change address
            </Button>
          </div>
        </section>
      </div>

      <AddressModal
        open={editing}
        draft={draft}
        saving={saving}
        onDraft={setDraft}
        onClose={() => setEditing(false)}
        onSave={() => void saveDraft()}
      />
    </div>
  );
}

function AddressModal({
  open,
  draft,
  saving,
  onDraft,
  onClose,
  onSave,
}: {
  open: boolean;
  draft: PickedLocation | null;
  saving: boolean;
  onDraft: (value: PickedLocation) => void;
  onClose: () => void;
  onSave: () => void;
}) {
  return (
    <Modal
      open={open}
      onClose={onClose}
      title="Where is the house?"
      description="Search for the address, then drag the pin onto the building."
      footer={
        <>
          <Button onClick={onClose}>Cancel</Button>
          <Button
            variant="primary"
            disabled={!draft}
            loading={saving}
            onClick={onSave}
          >
            Save location
          </Button>
        </>
      }
    >
      {open ? (
        <AddressPicker value={draft} onChange={onDraft} height={280} />
      ) : null}
    </Modal>
  );
}

/** The map itself: home marker, camera markers, and their field-of-view cones. */
function PropertyMap({
  home,
  layer,
  cameras,
  label,
}: {
  home: LatLon;
  layer: BaseLayer;
  cameras: CameraSpec[];
  label: string;
}) {
  const { containerRef, map } = useMapLibre({
    center: [home.lon, home.lat],
    zoom: 18,
    layer,
  });
  const homeMarker = useRef<Marker | null>(null);
  const camMarkers = useRef<Marker[]>([]);

  useEffect(() => {
    if (!map) return;
    map.easeTo({ center: [home.lon, home.lat], duration: 500 });
  }, [map, home.lat, home.lon]);

  // Home pin.
  useEffect(() => {
    if (!map) return;
    const el = document.createElement("div");
    el.className = "geo-pin geo-pin--home";
    el.setAttribute("role", "img");
    el.setAttribute("aria-label", label ? `Home: ${label}` : "Home");
    const marker = new maplibregl.Marker({ element: el, anchor: "bottom" })
      .setLngLat([home.lon, home.lat])
      .addTo(map);
    homeMarker.current = marker;
    return () => {
      marker.remove();
      homeMarker.current = null;
    };
  }, [map, home.lat, home.lon, label]);

  // Camera markers and cones.
  useEffect(() => {
    if (!map) return;
    const accent = token("--accent");
    const accentStrong = token("--accent-strong");

    const features = cameras.map((cam) => ({
      type: "Feature" as const,
      properties: { name: cam.name || cam.cam_id },
      geometry: {
        type: "Polygon" as const,
        coordinates: [fovCone(home, cam, CONE_RANGE_M)],
      },
    }));
    const data = { type: "FeatureCollection" as const, features };

    if (accent) {
      const existing = map.getSource(CONE_SOURCE);
      if (existing && "setData" in existing) {
        (existing as maplibregl.GeoJSONSource).setData(data);
      } else {
        map.addSource(CONE_SOURCE, { type: "geojson", data });
        map.addLayer({
          id: CONE_FILL,
          type: "fill",
          source: CONE_SOURCE,
          paint: { "fill-color": accent, "fill-opacity": 0.22 },
        });
        map.addLayer({
          id: CONE_LINE,
          type: "line",
          source: CONE_SOURCE,
          paint: {
            "line-color": accentStrong || accent,
            "line-width": 1.5,
            "line-opacity": 0.9,
          },
        });
      }
    }

    camMarkers.current = cameras.map((cam) => {
      const point = cameraLatLon(home, cam);
      const el = document.createElement("div");
      el.className = "geo-cam";
      el.setAttribute("role", "img");
      el.setAttribute("aria-label", `Camera: ${cam.name || cam.cam_id}`);
      return new maplibregl.Marker({ element: el })
        .setLngLat([point.lon, point.lat])
        .addTo(map);
    });

    return () => {
      for (const m of camMarkers.current) m.remove();
      camMarkers.current = [];
      removeConeLayers(map);
    };
  }, [map, cameras, home]);

  return (
    <div className="geo-stage__canvas">
      <div className="geo-map__canvas" ref={containerRef} />
    </div>
  );
}

function removeConeLayers(map: MapLibreMap): void {
  // The style may already be gone when the map is being destroyed.
  if (!map.getStyle()) return;
  for (const id of [CONE_FILL, CONE_LINE]) {
    if (map.getLayer(id)) map.removeLayer(id);
  }
  if (map.getSource(CONE_SOURCE)) map.removeSource(CONE_SOURCE);
}

export default GeoMap;
