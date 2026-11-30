import { EndpointError } from "../api/client";
import type { JSX } from "react";

export function QueryError({
  error,
  retry,
}: {
  error: Error;
  retry: () => void;
}): JSX.Element {
  const endpointError =
    error instanceof EndpointError ? error : new EndpointError("request", error.message);
  return (
    <div className="query-error" role="alert">
      <span>
        {endpointError.contractMismatch ? "Contract mismatch" : "Request failed"} ·{" "}
        <code>{endpointError.endpoint}</code> · {endpointError.message}
      </span>
      <button className="text-button" onClick={retry}>Retry</button>
    </div>
  );
}

export function LoadingSkeleton({ rows = 3 }: { rows?: number }): JSX.Element {
  return (
    <div className="skeleton-stack" role="status" aria-label="Loading">
      {Array.from({ length: rows }, (_, index) => (
        <div className="skeleton-line" key={index} />
      ))}
    </div>
  );
}
