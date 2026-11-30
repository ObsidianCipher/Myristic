import type { Violation } from "../../api/schemas";

export function severityCode(type: Violation["type"]): string {
  if (type === "red_light_jump") return "RLJ";
  if (type === "stop_line_encroachment") return "SLE";
  return "ZBR";
}

export function violationType(type: Violation["type"]): string {
  if (type === "red_light_jump") return "Red-light jump";
  if (type === "stop_line_encroachment") return "Stop-line encroachment";
  return "Zebra encroachment";
}

export function languageTag(language: string | null | undefined): string {
  if (language === "hi") return "hi";
  if (language === "ta") return "ta";
  return "en";
}
