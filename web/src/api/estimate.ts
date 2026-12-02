// A of task 11-27-ux-first-minutes (AC2, AC3; server: services/request_estimate.py, run-progress-contract.md): how long a
// live main-agent request usually takes on this deployment, `timing.estimate` beside the request clock. The server's
// estimate from its own finished requests, never part of the clock: shown labelled as an estimate, never as a
// percentage or as progress. Absent below 5 finished requests of the kind and once the request ended.

/** The keys a request's group matched: the narrowest group with 5 finished requests or more (`policy` always). */
export interface RequestEstimateBasis {
  policy: string;
  /** What the request started from: its words, a drawing (PDF / image / DXF / DWG), a STEP file, or an edit. */
  input?: 'text' | 'drawing' | 'step' | 'edit';
  /** The declared scope's structure (`single_part`, `assembly`, ...). */
  structure?: string;
  /** Bucket of the scope's component count: `1`, `2-4`, `5-9`, `10+`. */
  components?: string;
  /** Bucket of the adopted design's part definitions, the same buckets. */
  definitions?: string;
}

export interface RequestEstimate {
  /** p25 and p80 of the group's durations (accepted to terminal), in seconds, rounded to 5 s. */
  low_s: number;
  high_s: number;
  /** How many finished requests the group holds. */
  n: number;
  basis: RequestEstimateBasis;
}
