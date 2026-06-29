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
  lang = "en-US",
) {
  const [listening, setListening] = useState(false);
  const recRef = useRef<any>(null);
  // Keep latest callbacks without re-creating start().
  const resultCb = useRef(onResult);
  const errorCb = useRef(onError);
  resultCb.current = onResult;
  errorCb.current = onError;

  const stop = useCallback(() => {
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
    rec.continuous = false;
    rec.maxAlternatives = 1;

    rec.onresult = (e: any) => {
      const text = Array.from(e.results)
        .map((r: any) => r[0]?.transcript ?? "")
        .join("")
        .trim();
      if (text) resultCb.current(text);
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
      recRef.current = null;
      setListening(false);
    };

    recRef.current = rec;
    setListening(true);
    try {
      rec.start();
    } catch {
      recRef.current = null;
      setListening(false);
    }
  }, [lang]);

  // Abort any in-flight recognition when the component unmounts.
  useEffect(() => () => recRef.current?.abort?.(), []);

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
