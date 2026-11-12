import { useEffect, useMemo, useRef, useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { GeoJSON, MapContainer, useMap } from "react-leaflet";
import L from "leaflet";
import type { Feature, FeatureCollection } from "geojson";
import { fetchJson, joinUrl, type CountySummary, type CountySummaryData } from "./data";

type MetricKey = "pct_protected" | "pct_effective" | "pct_candidate_in_nypad";

const METRICS: { key: MetricKey; label: string; help: string }[] = [
  { key: "pct_protected", label: "Land protected", help: "Share of the county's land area inside NYPAD." },
  {
    key: "pct_effective",
    label: "Effective open space",
    help: "NYPAD land plus candidate open space not in NYPAD, as a share of land area.",
  },
  {
    key: "pct_candidate_in_nypad",
    label: "Open space parcels in NYPAD",
    help: "Of all open space parcels, the share that is in NYPAD.",
  },
];

// Light to dark green; counties with no value are grey.
const RAMP = ["#e5f5e0", "#bfe5b9", "#8fd08f", "#4fae6a", "#238b45", "#0b5d2b"];
const NO_DATA = "#e5e7eb";

const fmtPct = (v: number | null | undefined) => (v == null ? "no data" : `${v.toFixed(1)}%`);
const fmtMi = (v: number | null | undefined) =>
  v == null ? "no data" : `${v.toLocaleString(undefined, { maximumFractionDigits: 1 })} sq mi`;

/** Upper bound for the colour scale: the data maximum, rounded up to a tidy number. */
function niceMax(values: number[]) {
  const max = Math.max(0, ...values);
  if (max <= 0) return 1;
  const step = max > 50 ? 10 : max > 20 ? 5 : max > 10 ? 2 : 1;
  return Math.ceil(max / step) * step;
}

interface Props {
  dataUrl: string;
  /** Counties that have parcel data and can be opened. */
  openable: Set<string>;
  onSelect: (key: string) => void;
}

export default function StateMap({ dataUrl, openable, onSelect }: Props) {
  const [metric, setMetric] = useState<MetricKey>("pct_protected");
  const bounds = useQuery({
    queryKey: ["openspace-state-bounds", dataUrl],
    queryFn: () => fetchJson<FeatureCollection>(joinUrl(dataUrl, "county_summary.geojson")),
  });
  const summary = useQuery({
    queryKey: ["openspace-state-data", dataUrl],
    queryFn: () => fetchJson<CountySummaryData>(joinUrl(dataUrl, "county_summary.json")),
  });

  const counties = summary.data?.counties;
  const max = useMemo(
    () => niceMax(Object.values(counties ?? {}).map((c) => c[metric]).filter((v): v is number => v != null)),
    [counties, metric],
  );
  const colorFor = (key: string) => {
    const v = counties?.[key]?.[metric];
    if (v == null) return NO_DATA;
    return RAMP[Math.min(RAMP.length - 1, Math.floor((v / max) * RAMP.length))];
  };
  const style = (f?: Feature): L.PathOptions => ({
    color: "#ffffff",
    weight: 1,
    fillColor: colorFor(f?.properties?.key),
    fillOpacity: 0.95,
  });

  const layer = useRef<L.GeoJSON | null>(null);
  // Leaflet binds the click handler once, so read the latest props through a ref.
  const latest = useRef({ openable, onSelect });
  latest.current = { openable, onSelect };
  useEffect(() => {
    layer.current?.setStyle(style as L.StyleFunction);
  });

  const tooltip = (key: string, name: string) => {
    const c: CountySummary | undefined = counties?.[key];
    if (!c) return `<strong>${name}</strong>`;
    const rows = [
      `<strong>${name} County</strong>`,
      `Land protected: ${fmtPct(c.pct_protected)} (${fmtMi(c.nypad_sq_mi)} of ${fmtMi(c.land_sq_mi)})`,
      `Effective open space: ${fmtPct(c.pct_effective)}`,
      `Open space parcels in NYPAD: ${fmtPct(c.pct_candidate_in_nypad)}`,
    ];
    if (c.built) {
      rows.push(`Candidate, not in NYPAD: ${fmtMi(c.candidate_sq_mi)}`);
      rows.push(`Partly in NYPAD: ${fmtMi(c.partial_nypad_sq_mi)}`);
    } else rows.push("<em>Parcel data not built yet</em>");
    return rows.join("<br>");
  };

  const active = METRICS.find((m) => m.key === metric)!;
  const error = bounds.error || summary.error;
  const ready = bounds.data && counties;

  return (
    <div className="mt-6 flex flex-col gap-4 lg:flex-row">
      <div className="flex min-w-0 flex-1 flex-col lg:items-end">
        <div className="lg:w-72">
        <fieldset className="flex flex-col gap-1.5">
          <legend className="mb-1 text-xs font-medium text-gray-600">Show on the map</legend>
          {METRICS.map((m) => (
            <label key={m.key} className="flex items-center gap-1.5 text-sm text-gray-800">
              <input type="radio" name="state-metric" checked={metric === m.key} onChange={() => setMetric(m.key)} />
              {m.label}
            </label>
          ))}
        </fieldset>
        <p className="mt-2 max-w-xl text-sm text-gray-600">{active.help}</p>
        <p className="mt-4 text-sm text-gray-600">
          Click a county on the map, or choose one above, to list its open space parcels.
        </p>
        {summary.data && <p className="mt-2 text-xs text-gray-500">NYPAD file {summary.data.nypad}</p>}
        </div>
      </div>

      <div className="relative h-[560px] w-full overflow-hidden rounded-md border border-gray-200 bg-slate-50 lg:sticky lg:top-4 lg:w-[35%] lg:self-start">
        {ready && (
          <MapContainer
            center={[42.9, -75.5]}
            zoom={7}
            className="h-full w-full bg-slate-50"
            scrollWheelZoom={false}
            zoomSnap={0.25}
            attributionControl={false}
          >
            <GeoJSON
              ref={layer}
              data={bounds.data}
              style={style}
              onEachFeature={(f, l) => {
                const key = f.properties?.key as string;
                l.bindTooltip(tooltip(key, f.properties?.name), { sticky: true });
                l.on({
                  click: () => latest.current.openable.has(key) && latest.current.onSelect(key),
                  mouseover: () => (l as L.Path).setStyle({ weight: 2.5, color: "#111827" }),
                  mouseout: () => layer.current?.resetStyle(l as L.Path),
                });
              }}
            />
            <FitToData data={bounds.data} />
          </MapContainer>
        )}
        {ready && (
          <div className="absolute bottom-3 left-3 z-[1000] rounded bg-white/90 p-2 text-xs text-gray-700 shadow">
            <div className="mb-1 font-medium">{active.label}</div>
            <div className="flex">
              {RAMP.map((c, i) => (
                <div key={c}>
                  <div className="h-3 w-9" style={{ background: c }} />
                  <div>{Math.round((max * i) / RAMP.length)}%</div>
                </div>
              ))}
              <div>
                <div className="h-3 w-0" />
                <div>{max}%</div>
              </div>
            </div>
            <div className="mt-1 flex items-center gap-1.5">
              <span className="inline-block h-3 w-4" style={{ background: NO_DATA }} />
              No data (parcels not built)
            </div>
          </div>
        )}
        {!ready && !error && <p className="p-4 text-sm text-gray-600">Loading the statewide map…</p>}
        {error && <p className="p-4 text-sm text-red-700">Could not load the statewide map: {(error as Error).message}</p>}
      </div>
    </div>
  );
}

function FitToData({ data }: { data: FeatureCollection }) {
  const map = useMap();
  useEffect(() => {
    map.invalidateSize();
    map.fitBounds(L.geoJSON(data).getBounds(), { padding: [10, 10] });
  }, [map, data]);
  return null;
}
