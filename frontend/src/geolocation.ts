// On-demand geolocation with the browser's native permission prompt.
//
// We never track continuously and never store the position server-side: a fresh
// fix is requested only when a query needs "here", cached briefly in memory, and
// sent per request. getCurrentPosition() itself shows the permission dialog the
// first time and the browser remembers the choice afterwards.

export interface UserLocation {
  lat: number;
  lng: number;
  accuracy?: number;
  at: number; // epoch ms when captured
}

export type LocationError =
  | "unsupported"
  | "denied"
  | "unavailable"
  | "timeout"
  | "error";

// Consider a cached fix reusable for this long before re-fetching.
const FRESH_MS = 2 * 60 * 1000;

let cached: UserLocation | null = null;

export function cachedLocation(): UserLocation | null {
  if (cached && Date.now() - cached.at < FRESH_MS) return cached;
  return null;
}

export function requestLocation(): Promise<UserLocation> {
  return new Promise((resolve, reject) => {
    if (!("geolocation" in navigator)) {
      reject("unsupported" as LocationError);
      return;
    }
    navigator.geolocation.getCurrentPosition(
      (pos) => {
        cached = {
          lat: pos.coords.latitude,
          lng: pos.coords.longitude,
          accuracy: pos.coords.accuracy,
          at: Date.now(),
        };
        resolve(cached);
      },
      (err) => {
        const code =
          err.code === err.PERMISSION_DENIED
            ? "denied"
            : err.code === err.POSITION_UNAVAILABLE
            ? "unavailable"
            : err.code === err.TIMEOUT
            ? "timeout"
            : "error";
        reject(code as LocationError);
      },
      { enableHighAccuracy: true, timeout: 10000, maximumAge: FRESH_MS },
    );
  });
}

// ---------------------------------------------------------------------------
// Continuous live-location tracking.
//
// Once the user is signed in we watch position and push the latest fix to the
// backend (POST /api/location/ping) so the assistant already knows where they
// are and never asks "where are you?". To respect battery and quota we only
// ping on a SIGNIFICANT move or after a quiet interval — not on every raw
// sensor update. Only the latest fix is stored server-side (never a track).
// ---------------------------------------------------------------------------
import { api } from "./api/client";

const MIN_MOVE_M = 120; // metres moved before we bother the backend again
const MIN_INTERVAL_MS = 3 * 60 * 1000; // …or at least this often while stationary

let watchId: number | null = null;
let lastSent: { lat: number; lng: number; at: number } | null = null;
let lastError: LocationError | null = null;

// The most recent tracking error (e.g. "denied"), or null while healthy. Lets a
// display-only component reflect permission state without owning the watch.
export function getTrackingError(): LocationError | null {
  return lastError;
}

function metresBetween(aLat: number, aLng: number, bLat: number, bLng: number): number {
  const R = 6371000;
  const p1 = (aLat * Math.PI) / 180;
  const p2 = (bLat * Math.PI) / 180;
  const dp = ((bLat - aLat) * Math.PI) / 180;
  const dl = ((bLng - aLng) * Math.PI) / 180;
  const h = Math.sin(dp / 2) ** 2 + Math.cos(p1) * Math.cos(p2) * Math.sin(dl / 2) ** 2;
  return R * 2 * Math.asin(Math.sqrt(h));
}

async function maybePing(loc: UserLocation): Promise<void> {
  const now = Date.now();
  const movedEnough =
    !lastSent || metresBetween(lastSent.lat, lastSent.lng, loc.lat, loc.lng) >= MIN_MOVE_M;
  const staleEnough = !lastSent || now - lastSent.at >= MIN_INTERVAL_MS;
  if (!movedEnough && !staleEnough) return;

  lastSent = { lat: loc.lat, lng: loc.lng, at: now };
  try {
    await api.post("/api/location/ping", {
      lat: loc.lat,
      lng: loc.lng,
      accuracy: loc.accuracy,
      timezone: Intl.DateTimeFormat().resolvedOptions().timeZone,
      captured_at: new Date(loc.at).toISOString(),
    });
  } catch {
    // A failed ping is non-fatal: the watch keeps running and the next
    // significant move retries. Reset lastSent so we retry promptly.
    lastSent = null;
  }
}

// Begin watching the device position and syncing it to the backend. Idempotent.
export function startTracking(onError?: (err: LocationError) => void): void {
  if (watchId !== null) return; // already tracking
  if (!("geolocation" in navigator)) {
    onError?.("unsupported");
    return;
  }
  watchId = navigator.geolocation.watchPosition(
    (pos) => {
      lastError = null;
      cached = {
        lat: pos.coords.latitude,
        lng: pos.coords.longitude,
        accuracy: pos.coords.accuracy,
        at: Date.now(),
      };
      void maybePing(cached);
    },
    (err) => {
      const code =
        err.code === err.PERMISSION_DENIED
          ? "denied"
          : err.code === err.POSITION_UNAVAILABLE
          ? "unavailable"
          : err.code === err.TIMEOUT
          ? "timeout"
          : "error";
      lastError = code as LocationError;
      onError?.(code as LocationError);
    },
    { enableHighAccuracy: true, timeout: 15000, maximumAge: 60000 },
  );
}

export function stopTracking(): void {
  if (watchId !== null) {
    navigator.geolocation.clearWatch(watchId);
    watchId = null;
  }
  lastSent = null;
}

export function locationErrorMessage(err: LocationError): string {
  switch (err) {
    case "unsupported":
      return "This browser can't share your location.";
    case "denied":
      return "Location access was blocked. Enable it in your browser's site settings to use “here”.";
    case "unavailable":
      return "Your location couldn't be determined right now. Please try again.";
    case "timeout":
      return "Getting your location took too long. Please try again.";
    default:
      return "Couldn't get your location. Please try again.";
  }
}
