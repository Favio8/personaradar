/** Vermilion seal with a quarter radar sweep (Ink & Vermilion brand mark). */
export default function InkSealMark({ className = 'radar-mark' }: { className?: string }) {
  return (
    <svg className={className} viewBox="0 0 34 34" aria-hidden="true" focusable="false">
      <rect x="1" y="1" width="32" height="32" rx="3" fill="#C8372D" />
      <rect x="3.5" y="3.5" width="27" height="27" rx="1.5" fill="none" stroke="#FFFDF8" strokeOpacity="0.5" strokeWidth="1" />
      <g fill="none" stroke="#FFFDF8" strokeLinecap="square" strokeWidth="1.8">
        <path d="M8 26V8M8 26H26" />
        <path d="M8 20A6 6 0 0 1 14 26" />
        <path d="M8 14A12 12 0 0 1 20 26" />
        <path d="M8 8A18 18 0 0 1 26 26" strokeOpacity="0.7" />
        <path d="M8 26L20.5 13.5" strokeWidth="1.4" />
      </g>
      <rect x="17.5" y="11" width="3.4" height="3.4" fill="#FFFDF8" />
    </svg>
  )
}
