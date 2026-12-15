export default function HerizonLogo({
  size = 32,
  title = "Herizon"
}: {
  size?: number;
  title?: string;
}) {
  return (
    <svg
      xmlns="http://www.w3.org/2000/svg"
      viewBox="0 0 256 256"
      width={size}
      height={size}
      role="img"
      aria-label={title}
      className="herizon-logo"
      data-testid="herizon-logo"
    >
      <rect width="256" height="256" rx="52" fill="#101820" />
      <path d="M42 128c0-47 38-86 86-86s86 39 86 86-38 86-86 86" fill="none" stroke="#334352" strokeWidth="10" />
      <path d="M58 128c0-39 31-70 70-70 28 0 53 17 64 41" fill="none" stroke="#62d4c7" strokeWidth="12" strokeLinecap="round" />
      <circle cx="194" cy="104" r="13" fill="#62d4c7" />
      <path d="M78 94v71h43M143 94v71" fill="none" stroke="#f1f5f7" strokeWidth="17" strokeLinecap="round" strokeLinejoin="round" />
    </svg>
  );
}
