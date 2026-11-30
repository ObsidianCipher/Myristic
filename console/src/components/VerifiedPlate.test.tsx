import { render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import { VerifiedPlate } from "./VerifiedPlate";

describe("verified plate display", () => {
  it("never renders plate text unless plate status is verified", () => {
    render(<VerifiedPlate status="unverified" text="DO-NOT-SHOW" reason="low confidence" />);
    expect(screen.getByText("Plate not verified · low confidence")).toBeInTheDocument();
    expect(screen.queryByText("DO-NOT-SHOW")).not.toBeInTheDocument();
  });
});
