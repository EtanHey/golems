export function gridLabels(min: number, max: number, compact = false): string[] {
  const step = (max - min) / 4;
  return Array.from({ length: 5 }, (_, i) => {
    const tick = i === 4 ? max : min + step * i;
    const unit = !compact ? 1 : tick >= 1e6 ? 1e6 : tick >= 1e3 ? 1e3 : 1;
    const suffix = unit === 1e6 ? "M" : unit === 1e3 ? "K" : "";
    for (let places = suffix ? 1 : 0; places <= 100; places++) {
      const label = (tick / unit).toFixed(places);
      if (Math.abs(Number(label) * unit - tick) <= step * 0.02) {
        return label === "-0" ? "0" : label + suffix;
      }
    }
    return String(tick / unit) + suffix;
  });
}
