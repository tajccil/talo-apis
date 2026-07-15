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

// Merge a freshly-seen transcript segment onto what we've built so far, so the
// live text only ever GROWS and never drops earlier words. Handles the three
// shapes browsers throw at us:
//  - cumulative snapshot that extends the accumulator ("what do" → "what do i")
//  - stale shorter re-emission (keep the longer text we already have)
//  - a continuation that overlaps the tail ("what do i" + "i have" → "what do i have")
//  - a genuinely new segment (append with a space)
function mergeSegment(acc: string, seg: string): string {
  if (!acc) return seg;
  if (seg.startsWith(acc)) return seg; // cumulative snapshot extends the tail
  if (acc.startsWith(seg)) return acc; // stale shorter snapshot — keep the longer
  const max = Math.min(acc.length, seg.length);
  for (let k = max; k > 0; k--) {
    if (acc.slice(-k) === seg.slice(0, k)) return acc + seg.slice(k); // overlap
  }
  return acc + " " + seg; // genuinely new segment
}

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

    // The best full transcript so far, delivered once (on end) so we don't send a
    // half-finished sentence when the user is only pausing.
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
      // Rebuild the ENTIRE transcript from scratch on every event, then show it.
      // `e.results` always holds the whole session (all finalised results plus the
      // trailing interim ones), so we never carry accumulator state across events —
      // that persistence was what dropped/duplicated earlier words mid-sentence.
      //
      // We merge EVERY result (final AND interim) in order via mergeSegment, so
      // the live text only grows — earlier words never disappear while you keep
      // talking. That was the bug: only the last interim chunk used to survive,
      // so mid-sentence the box would blank out and just show the trailing words.
      // Reset the silence countdown on every bit of speech.
      let live = "";
      for (const r of Array.from(e.results) as any[]) {
        const t = (r[0]?.transcript ?? "").trim();
        if (t) live = mergeSegment(live, t);
      }
      live = live.trim();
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
