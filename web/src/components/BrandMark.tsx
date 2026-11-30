/** The compass mark shown beside the product name. Decorative: the name itself is the text. */
export function BrandMark({ size = 26 }: { size?: number }) {
  return (
    <svg
      aria-hidden="true"
      width={size}
      height={size}
      viewBox="0 0 24 24"
      fill="none"
      stroke="#c8a45c"
      strokeWidth="1.5"
      strokeLinecap="round"
      strokeLinejoin="round"
    >
      <circle cx="12" cy="12" r="9.25" />
      <path d="M15.6 8.4l-2 5.2-5.2 2 2-5.2z" />
    </svg>
  );
}
