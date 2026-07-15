import { useEffect, useState } from "react";
import { api } from "../api/client";
import { LocationError, getTrackingError, locationErrorMessage } from "../geolocation";

interface LocationContext {
  available: boolean;
  address?: string | null;
  city?: string | null;
  country?: string | null;
  is_fresh?: boolean;
}

// Display-only status pill for the live location. Tracking itself is started
// app-wide (see App.tsx); this just reflects it: the current city once known, a
// "locating…" state, or a permission hint.
export default function LiveLocationBadge() {
  const [ctx, setCtx] = useState<LocationContext | null>(null);
  const [err, setErr] = useState<LocationError | null>(null);

  useEffect(() => {
    let cancelled = false;
    async function refresh() {
      setErr(getTrackingError());
      try {
        const data = await api.get<LocationContext>("/api/location");
        if (!cancelled) setCtx(data);
      } catch {
        /* transient — the poll retries */
      }
    }
    refresh();
    const timer = window.setInterval(refresh, 60 * 1000);
    return () => {
      cancelled = true;
      window.clearInterval(timer);
    };
  }, []);

  if (err === "denied") {
    return (
      <span className="loc-badge blocked" title={locationErrorMessage(err)}>
        📍 Location off
      </span>
    );
  }

  const label = ctx?.available && (ctx.city || ctx.address) ? ctx.city || ctx.address : "Locating…";
  return (
    <span className={`loc-badge ${ctx?.available ? "on" : ""}`} title={ctx?.address || "Live location"}>
      📍 {label}
    </span>
  );
}
