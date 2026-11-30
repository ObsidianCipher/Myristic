import type { JSX } from "react";

export function VerifiedPlate({
  status,
  text,
  reason,
}: {
  status: string | null | undefined;
  text: string | null | undefined;
  reason?: string | null;
}): JSX.Element {
  if (status === "verified" && text) {
    return <span className="plate-value">{text}</span>;
  }
  return <span className="plate-missing">Plate not verified{reason ? ` · ${reason}` : ""}</span>;
}

