"use client";

import { useEffect, useState } from "react";

const LINES = [
  ["Drop", "in", "the", "long", "cut."],
  ["Keep", "the", "parts", "people", "replay."],
];
const WORD_COUNT = LINES.reduce((n, line) => n + line.length, 0);

/**
 * The headline is set the way the product sets captions: each word lights up
 * as it is "spoken". The sweep runs once on load and then rests.
 */
export default function KaraokeHeadline() {
  const [active, setActive] = useState(-1);

  useEffect(() => {
    if (window.matchMedia("(prefers-reduced-motion: reduce)").matches) return;
    let index = -1;
    let timer: ReturnType<typeof setTimeout>;
    const tick = () => {
      index += 1;
      if (index >= WORD_COUNT) {
        setActive(-1);
        return;
      }
      setActive(index);
      timer = setTimeout(tick, index === LINES[0].length - 1 ? 520 : 290);
    };
    timer = setTimeout(tick, 600);
    return () => clearTimeout(timer);
  }, []);

  let counter = 0;
  return (
    <h1
      aria-label={LINES.map((line) => line.join(" ")).join(" ")}
      className="font-display text-[clamp(2.6rem,6.2vw,5rem)] font-extrabold leading-[0.98] tracking-[-0.02em]"
    >
      {LINES.map((line, lineIndex) => (
        <span key={lineIndex} aria-hidden="true" className="block">
          {line.map((word) => {
            const isActive = counter === active;
            counter += 1;
            return (
              <span
                key={word + counter}
                className={`mr-[0.24em] inline-block origin-bottom-left transition-[color,transform] duration-150 ${
                  isActive ? "scale-[1.06] text-cue" : "text-paper"
                }`}
              >
                {word}
              </span>
            );
          })}
        </span>
      ))}
    </h1>
  );
}
