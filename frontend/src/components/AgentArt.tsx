// Original line pictures for the three agents of a run, one per card in the Run now window.
// Colours come from the theme's CSS variables, and the card's data-state drives the motion
// (styles.css, "Agent pictures"): the Planner's route is drawn, the Researcher's lens scans
// a page and the globe turns, the Trader's candles move and the trend line draws.

import type { ReactElement } from "react";
import type { AgentId } from "../api";

function Badges() {
  return (
    <>
      <g className="art-badge art-badge-fail"><circle cx="226" cy="14" r="10"/><path d="M226 8.5V15M226 19.5V20"/></g>
      <g className="art-badge art-badge-stop"><circle cx="226" cy="14" r="10"/><path d="M222.8 10V18M229.2 10V18"/></g>
    </>
  );
}

const ART: Record<AgentId, () => ReactElement> = {
  planner: () => (
    <>
      <rect className="art-bg" x="0" y="0" width="240" height="90" rx="10"/>
      <g className="art-grid"><path d="M0 30H240M0 60H240M60 0V90M120 0V90M180 0V90"/></g>
      <circle className="art-soft" cx="42" cy="45" r="22"/>
      <path className="art-accent" d="M42 45V23A22 22 0 0 1 63.6 49.4Z"/>
      <circle className="art-hole" cx="42" cy="45" r="9"/>
      <path className="art-route" d="M70 46C100 14 128 76 160 50S184 32 192 34"/>
      <circle className="art-node n1" cx="98" cy="31" r="5"/>
      <circle className="art-node n2" cx="135" cy="60" r="5"/>
      <circle className="art-node n3" cx="170" cy="44" r="5"/>
      <line className="art-pole" x1="194" y1="58" x2="194" y2="22"/>
      <path className="art-flag" d="M194 22L214 28.5L194 35Z"/>
    </>
  ),
  researcher: () => (
    <>
      <rect className="art-bg" x="0" y="0" width="240" height="90" rx="10"/>
      <g className="art-grid"><path d="M0 30H240M0 60H240M60 0V90M120 0V90M180 0V90"/></g>
      <rect className="art-paper" x="24" y="14" width="112" height="62" rx="7"/>
      <rect className="art-line l1" x="36" y="25" width="62" height="6" rx="3"/>
      <rect className="art-line l2" x="36" y="38" width="88" height="4" rx="2"/>
      <rect className="art-line l3" x="36" y="48" width="76" height="4" rx="2"/>
      <rect className="art-line l4" x="36" y="58" width="82" height="4" rx="2"/>
      <circle className="art-globe" cx="190" cy="45" r="24"/>
      <ellipse className="art-globe art-meridian" cx="190" cy="45" rx="11" ry="24"/>
      <path className="art-globe" d="M166 45H214M170 33H210M170 57H210"/>
      <g className="art-lens"><circle cx="58" cy="40" r="13"/><line x1="67.5" y1="49.5" x2="78" y2="60"/></g>
    </>
  ),
  trader: () => (
    <>
      <rect className="art-bg" x="0" y="0" width="240" height="90" rx="10"/>
      <g className="art-grid"><path d="M0 30H240M0 60H240M60 0V90M120 0V90M180 0V90"/></g>
      <line className="art-axis" x1="20" y1="78" x2="222" y2="78"/>
      <g className="art-candle c1 art-up"><line className="art-wick" x1="40" y1="50" x2="40" y2="74"/><rect x="34" y="56" width="12" height="14" rx="2"/></g>
      <g className="art-candle c2 art-down"><line className="art-wick" x1="68" y1="46" x2="68" y2="72"/><rect x="62" y="50" width="12" height="16" rx="2"/></g>
      <g className="art-candle c3 art-up"><line className="art-wick" x1="96" y1="40" x2="96" y2="68"/><rect x="90" y="44" width="12" height="18" rx="2"/></g>
      <g className="art-candle c4 art-up"><line className="art-wick" x1="124" y1="32" x2="124" y2="62"/><rect x="118" y="36" width="12" height="20" rx="2"/></g>
      <g className="art-candle c5 art-down"><line className="art-wick" x1="152" y1="36" x2="152" y2="64"/><rect x="146" y="40" width="12" height="16" rx="2"/></g>
      <g className="art-candle c6 art-up"><line className="art-wick" x1="180" y1="20" x2="180" y2="54"/><rect x="174" y="24" width="12" height="24" rx="2"/></g>
      <path className="art-trend" d="M26 54L54 50L82 42L110 36L138 26L166 30L190 14L204 10"/>
      <path className="art-arrow" d="M194.6 6.7L204 10L197.7 17.7"/>
    </>
  ),
};

export function AgentArt({ id }: { id: AgentId }) {
  const Art = ART[id];
  return (
    <svg className="agent-art" data-agent={id} viewBox="0 0 240 90" preserveAspectRatio="xMidYMid meet" aria-hidden="true">
      <Art />
      <Badges />
    </svg>
  );
}
