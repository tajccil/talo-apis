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
