import { scoreTone } from "@/lib/format";

interface Props {
  score: number;
  size?: "sm" | "lg";
}

/** Virality score, 1-100. Colour follows the score ramp: grey, teal, yellow, hot pink. */
export default function ScoreBadge({ score, size = "sm" }: Props) {
  const tone = scoreTone(score);
  if (size === "lg") {
    return (
      <div className={`inline-flex items-end gap-2 rounded-md px-3 py-2 ${tone.bg}`}>
        <span className={`tnum font-display text-4xl font-extrabold leading-none ${tone.text}`}>{score}</span>
        <span className="pb-0.5 text-xs leading-tight text-mute">
          <span className={`block font-semibold ${tone.text}`}>{tone.label}</span>
          virality score out of 100
        </span>
      </div>
    );
  }
  return (
    <span
      className={`tnum inline-flex min-w-[2.6rem] items-center justify-center rounded px-2 py-1 font-display text-lg font-bold leading-none ${tone.bg} ${tone.text}`}
      aria-label={`Virality score ${score} out of 100`}
      title={`${tone.label}: virality score ${score} out of 100`}
    >
      {score}
    </span>
  );
}
