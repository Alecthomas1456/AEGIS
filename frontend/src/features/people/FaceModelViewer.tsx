import { Cube } from "@phosphor-icons/react";
import { useState } from "react";
import { Badge, Button, Card } from "../../design/primitives";
import { Notice } from "./charts";
import {
  postEmpty,
  type FaceCoverage,
  type FaceModelResult,
} from "./api";

/**
 * Human names for the pose bins, matching `HUMAN_BIN_NAMES` in
 * `backend/intel/face3d.py`. Kept short here because they are list items.
 */
const BIN_LABEL: Record<string, string> = {
  frontal: "Straight on",
  left: "Three-quarter, their left",
  right: "Three-quarter, their right",
  up: "Looking up at them",
  down: "Looking down at them",
  profile_l: "Full left profile",
  profile_r: "Full right profile",
};

/** Where each bin sits on the little head diagram, in viewBox units. */
const BIN_POINT: Record<string, [number, number]> = {
  profile_l: [16, 60],
  left: [36, 56],
  frontal: [60, 56],
  right: [84, 56],
  profile_r: [104, 60],
  up: [60, 24],
  down: [60, 92],
};

export interface FaceModelViewerProps {
  personId: string;
  coverage: FaceCoverage | null;
  /** Why coverage could not be read, when it could not. */
  coverageError: string | null;
  onRefresh: () => void;
}

/**
 * Face coverage and the multi-view build.
 *
 * The builder produces a pose-binned atlas plus a five-point 3D landmark set.
 * It is NOT a photoreal mesh, and this component never implies one: the mesh
 * line reflects `mesh_available` verbatim and shows the backend's own reason
 * when it is false.
 */
export function FaceModelViewer({
  personId,
  coverage,
  coverageError,
  onRefresh,
}: FaceModelViewerProps) {
  const [building, setBuilding] = useState(false);
  const [result, setResult] = useState<FaceModelResult | null>(null);
  const [error, setError] = useState<string | null>(null);

  const build = async () => {
    setBuilding(true);
    setError(null);
    try {
      const out = await postEmpty<FaceModelResult>(
        `/api/intel/face-model/${encodeURIComponent(personId)}`,
      );
      setResult(out);
      onRefresh();
    } catch (e) {
      setError(e instanceof Error ? e.message : "Building the face model failed");
    } finally {
      setBuilding(false);
    }
  };

  const bins = coverage?.bins ?? Object.keys(BIN_LABEL);
  const filled = new Set(coverage?.filled ?? []);

  return (
    <Card
      title="Face coverage"
      action={
        <Button
          size="sm"
          variant="secondary"
          icon={<Cube size={16} />}
          loading={building}
          onClick={build}
        >
          Build face model
        </Button>
      }
    >
      {coverageError ? (
        <Notice tone="warn">
          Face coverage is unavailable: {coverageError}
        </Notice>
      ) : !coverage ? (
        <Notice>Reading which angles of this face have been captured…</Notice>
      ) : (
        <>
          <div className="coverage">
            <svg
              className="coverage__diagram"
              width="132"
              height="118"
              viewBox="0 0 120 116"
              role="img"
              aria-label={`${filled.size} of ${bins.length} viewing angles captured`}
            >
              <ellipse
                cx="60"
                cy="58"
                rx="24"
                ry="30"
                fill="var(--surface-3)"
                stroke="var(--line-strong)"
              />
              <circle cx="52" cy="52" r="2.5" fill="var(--text-3)" />
              <circle cx="68" cy="52" r="2.5" fill="var(--text-3)" />
              <path
                d="M53 70 Q60 75 67 70"
                fill="none"
                stroke="var(--text-3)"
                strokeWidth="1.5"
                strokeLinecap="round"
              />
              {bins.map((bin) => {
                const point = BIN_POINT[bin];
                if (!point) return null;
                const on = filled.has(bin);
                return (
                  <g key={bin}>
                    <circle
                      cx={point[0]}
                      cy={point[1]}
                      r="7"
                      fill={on ? "var(--accent)" : "var(--surface)"}
                      stroke={on ? "var(--accent)" : "var(--line-strong)"}
                      strokeWidth="1.5"
                    />
                    {on ? (
                      <path
                        d={`M${point[0] - 3} ${point[1]} l2.2 2.4 l3.8 -4.4`}
                        fill="none"
                        stroke="var(--text-on-accent)"
                        strokeWidth="1.6"
                        strokeLinecap="round"
                        strokeLinejoin="round"
                      />
                    ) : null}
                  </g>
                );
              })}
            </svg>

            <ul className="coverage__legend">
              {bins.map((bin) => {
                const on = filled.has(bin);
                return (
                  <li
                    key={bin}
                    className={
                      on ? "coverage__item coverage__item--filled" : "coverage__item"
                    }
                  >
                    <span className="coverage__marker" aria-hidden="true" />
                    <span className="t-caption">{BIN_LABEL[bin] ?? bin}</span>
                    <span className="t-micro" style={{ color: "var(--text-3)" }}>
                      {on ? "captured" : "missing"}
                    </span>
                  </li>
                );
              })}
            </ul>
          </div>

          <p
            className="t-caption dossier__note"
            style={{ marginTop: "var(--s-3)" }}
          >
            {coverage.filled.length} of {coverage.bins.length} angles captured.{" "}
            {coverage.needed}
          </p>
        </>
      )}

      {error ? (
        <div style={{ marginTop: "var(--s-3)" }}>
          <Notice tone="warn">{error}</Notice>
        </div>
      ) : null}

      {result ? (
        <div style={{ marginTop: "var(--s-4)" }}>
          <BuildResult result={result} />
        </div>
      ) : null}
    </Card>
  );
}

function BuildResult({ result }: { result: FaceModelResult }) {
  if (!result.available) {
    return (
      <Notice tone="warn">
        {result.reason ?? "The face model could not be built."}
        {result.hint ? ` Install hint: ${result.hint}` : ""}
      </Notice>
    );
  }

  const points = result.point_set;
  const tiles = result.atlas_tiles ?? [];

  return (
    <div style={{ display: "flex", flexDirection: "column", gap: "var(--s-3)" }}>
      <div className="dossier__badges">
        <Badge tone="ok" dot>
          Atlas built
        </Badge>
        <Badge tone={points?.available ? "accent" : "neutral"} dot>
          {points?.available
            ? `${Object.keys(points.points ?? {}).length} 3D landmarks`
            : "No 3D landmarks"}
        </Badge>
        <Badge tone={result.mesh_available ? "accent" : "neutral"} dot>
          {result.mesh_available ? "3D mesh fitted" : "No 3D mesh"}
        </Badge>
      </div>

      <p className="t-caption dossier__note">
        This produces a multi-view texture atlas
        {tiles.length ? ` (${tiles.length} aligned views)` : ""} and a small set
        of triangulated facial landmarks. It is not a photorealistic head model.
      </p>

      {points?.available && points.residual_px != null ? (
        <p className="t-caption dossier__note">
          Landmark fit residual: {points.residual_px.toFixed(2)} px across{" "}
          {points.views_used ?? 0} views. A high residual means the angles
          disagree and the points should not be trusted.
        </p>
      ) : points && !points.available ? (
        <Notice>{points.reason ?? "Not enough distinct angles to triangulate."}</Notice>
      ) : null}

      {!result.mesh_available ? (
        <Notice>{result.mesh_reason ?? "No 3D morphable model basis is installed."}</Notice>
      ) : null}

      {result.problems && result.problems.length > 0 ? (
        <Notice tone="warn">
          {result.problems.length} stored view
          {result.problems.length === 1 ? "" : "s"} could not be used:{" "}
          {result.problems
            .slice(0, 3)
            .map((p) => p.reason)
            .join("; ")}
          .
        </Notice>
      ) : null}
    </div>
  );
}

export default FaceModelViewer;
