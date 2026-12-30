// Work in decimal units so quarter steps don't expose floating-point noise
// or collapse distinct ticks on a narrow range with a large offset.
export function gridLabels(min: number, max: number, compact = false): string[] {
  const ends = [min, max].map(value => {
    const [mantissa, exponent = "0"] = String(value).split("e");
    const decimals = (mantissa.split(".")[1]?.length ?? 0) - Number(exponent);
    return { digits: BigInt(mantissa.replace(".", "")), decimals };
  });
  // Dividing by four needs at most two more decimal places.
  const places = Math.max(0, ...ends.map(end => end.decimals)) + 2;
  const [low, high] = ends.map(end => end.digits * 10n ** BigInt(places - end.decimals));
  const unit = 10n ** BigInt(places);
  return Array.from({ length: 5 }, (_, i) => {
    const tick = low + (high - low) * BigInt(i) / 4n;
    const shift = !compact ? 0 : tick >= 1000000n * unit ? 6 : tick >= 1000n * unit ? 3 : 0;
    const split = places + shift;
    const digits = (tick < 0n ? -tick : tick).toString().padStart(split + 1, "0");
    const fraction = digits.slice(-split).replace(/0+$/, "") || (shift ? "0" : "");
    const number = digits.slice(0, -split) + (fraction ? "." + fraction : "");
    return (tick < 0n ? "-" : "") + number + (shift === 6 ? "M" : shift ? "K" : "");
  });
}
