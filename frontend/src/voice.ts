// Browser-native voice: speech-to-text (Web Speech API) and text-to-speech
// (speechSynthesis). No backend, no API keys, free. Feature-detected so the UI
// can hide the controls where the browser doesn't support them.
//
// Notes:
// - Mic access requires a secure context (HTTPS or localhost).
// - SpeechRecognition: Chrome/Edge/Android + Safari/iOS (webkit-prefixed); not Firefox.
// - speechSynthesis is near-universal. Both must first be triggered by a user gesture.
import { useCallback, useEffect, useRef, useState } from "react";

// The constructor isn't in TS's DOM lib, so resolve it dynamically.
const SpeechRecognitionImpl: any =
  typeof window !== "undefined"
    ? (window as any).SpeechRecognition || (window as any).webkitSpeechRecognition
    : null;

export const dictationSupported = !!SpeechRecognitionImpl;
export const ttsSupported = typeof window !== "undefined" && "speechSynthesis" in window;

export type DictationError = "not-allowed" | "no-speech" | "audio-capture" | "other";

/**
 * Dictation hook. Calls `onResult` with the (live, then final) transcript while
 * the user speaks; the caller decides what to do with it (e.g. fill the input).
 */
export function useDictation(
  onResult: (text: string) => void,
  onError?: (err: DictationError) => void,
  onFinal?: (text: string) => void,
  lang = "en-US",
  // How long to keep listening through silence before finalising. Gives the
  // user room to pause and think mid-sentence without being cut off.
  silenceMs = 3000,
) {
  const [listening, setListening] = useState(false);
  const recRef = useRef<any>(null);
  const silenceRef = useRef<any>(null); // pending "stop after silence" timer
  // Keep latest callbacks without re-creating start().
  const resultCb = useRef(onResult);
  const errorCb = useRef(onError);
  const finalCb = useRef(onFinal);
  resultCb.current = onResult;
  errorCb.current = onError;
  finalCb.current = onFinal;

  const clearSilence = () => {
    if (silenceRef.current) {
      clearTimeout(silenceRef.current);
      silenceRef.current = null;
    }
  };

  const stop = useCallback(() => {
    clearSilence();
    try {
      recRef.current?.stop();
    } catch {
      /* ignore */
    }
  }, []);

  const start = useCallback(() => {
    if (!SpeechRecognitionImpl || recRef.current) return;
    const rec = new SpeechRecognitionImpl();
    rec.lang = lang;
    rec.interimResults = true;
    // Stay listening across short pauses; WE decide when to stop (after
    // `silenceMs` of quiet), so a mid-sentence pause doesn't cut the user off.
    rec.continuous = true;
    rec.maxAlternatives = 1;

    // The finalised text so far (across pauses) and the best transcript so far,
    // delivered once (on end) so we don't send a half-finished sentence when the
    // user is only pausing.
    let committed = "";
    let latest = "";
    const armSilence = () => {
      clearSilence();
      silenceRef.current = setTimeout(() => {
        try {
          rec.stop(); // → onend, which delivers `latest` to onFinal
        } catch {
          /* ignore */
        }
      }, silenceMs);
    };

    rec.onresult = (e: any) => {
      // Fold in finalised segments + the current interim tail so the caller can
      // show live text; reset the silence countdown on every bit of speech.
      //
      // Desktop Chrome emits each final result as a NEW distinct segment, so we
      // append. Android Chrome (continuous mode) instead re-emits CUMULATIVE
      // snapshots as separate results ("start", "start at", "start at 9:00"…);
      // blindly appending those gives the classic "startstart atstart at…"
      // duplication. So: if a final extends what we already have (prefix match),
      // it's a cumulative snapshot → replace; otherwise it's new → append.
      let interim = "";
      for (const r of Array.from(e.results) as any[]) {
        const t = (r[0]?.transcript ?? "").trim();
        if (!t) continue;
        if (r.isFinal) {
          if (!committed) committed = t;
          else if (t.startsWith(committed)) committed = t; // cumulative growth
          else if (committed.startsWith(t)) {
            /* stale shorter snapshot — keep the longer `committed` */
          } else committed = committed + " " + t; // genuinely new segment
        } else {
          interim = t; // interim is itself cumulative → keep only the latest tail
        }
      }
      const live = (committed + (interim ? " " + interim : "")).trim();
      if (live) {
        latest = live;
        resultCb.current(live);
      }
      armSilence();
    };
    rec.onerror = (e: any) => {
      const code: DictationError =
        e?.error === "not-allowed" || e?.error === "service-not-allowed"
          ? "not-allowed"
          : e?.error === "no-speech"
          ? "no-speech"
          : e?.error === "audio-capture"
          ? "audio-capture"
          : "other";
      errorCb.current?.(code);
    };
    rec.onend = () => {
      clearSilence();
      recRef.current = null;
      setListening(false);
      // Deliver the full utterance once, now that the user has gone quiet.
      const done = latest.trim();
      if (done) finalCb.current?.(done);
    };

    recRef.current = rec;
    setListening(true);
    try {
      rec.start();
      armSilence(); // also handles the "tapped mic but said nothing" case
    } catch {
      recRef.current = null;
      setListening(false);
    }
  }, [lang, silenceMs]);

  // Abort any in-flight recognition when the component unmounts.
  useEffect(
    () => () => {
      clearSilence();
      recRef.current?.abort?.();
    },
    [],
  );

  return { supported: dictationSupported, listening, start, stop };
}

/** Speak `text` aloud, cancelling anything already speaking. */
export function speak(text: string, lang = "en-US") {
  if (!ttsSupported || !text.trim()) return;
  window.speechSynthesis.cancel();
  const u = new SpeechSynthesisUtterance(text);
  u.lang = lang;
  u.rate = 1;
  u.pitch = 1;
  window.speechSynthesis.speak(u);
}

export function stopSpeaking() {
  if (ttsSupported) window.speechSynthesis.cancel();
}
