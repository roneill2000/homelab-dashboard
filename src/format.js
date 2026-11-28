// Shared formatters for the dashboard (Design B, item 3).
// One family of rules everywhere:
//   RAM/VRAM: binary MiB/GiB, >= 1,024 MiB shown as GiB; disks: decimal MB/GB/TB.
//   One space before the unit ("40 °C", "15.2 GiB").
//   One relative-time helper; one token-count style.

const valid = v => v !== null && v !== undefined && Number.isFinite(Number(v));

// Number with up to `dp` fraction digits, grouped; '—' when not a number.
export const num = (v, dp = 0) => valid(v) ? Number(v).toLocaleString(undefined, { maximumFractionDigits: dp }) : '—';

// Binary memory (MiB in, MiB/GiB out). >= 1024 MiB shown as GiB.
export const fmtMem = (mib, dp = 1) => {
  if (!valid(mib)) return null;
  const m = Number(mib);
  if (m >= 1024) return `${num(m / 1024, dp)} GiB`;
  return `${num(m, 0)} MiB`;
};

// Decimal disk size in bytes (decimal MB/GB/TB).
export const fmtDisk = (bytes, dp = 1) => {
  if (!valid(bytes)) return null;
  const b = Number(bytes);
  if (b >= 1e12) return `${num(b / 1e12, 2)} TB`;
  if (b >= 1e9) return `${num(b / 1e9, dp)} GB`;
  return `${num(b / 1e6, 0)} MB`;
};

// Throughput in bytes per second, shown in decimal MB/s.
export const fmtRate = (bytesPerSec, dp = 1) => valid(bytesPerSec) ? `${num(Number(bytesPerSec) / 1e6, dp)} MB/s` : null;

// One relative-time helper. Seconds in, short phrase out.
export const fmtRelative = (seconds) => {
  if (!valid(seconds) || Number(seconds) < 0) return null;
  const s = Number(seconds);
  if (s < 3600) return `${Math.max(1, Math.round(s / 60))} min ago`;
  if (s < 172800) return `${Math.round(s / 3600)} h ago`;
  return `${Math.round(s / 86400)} days ago`;
};

// One token-count style: plain below 1 000, one decimal K up to 1 000 000,
// whole-or-one-decimal M above.
export const fmtTokens = (n) => {
  if (!valid(n)) return null;
  const x = Number(n);
  if (x >= 1e6) return `${x >= 1e7 ? Math.round(x / 1e6) : (x / 1e6).toFixed(1)}M`;
  if (x >= 1000) return `${(x / 1000).toFixed(x < 10000 ? 1 : 0)}K`;
  return String(Math.round(x));
};

