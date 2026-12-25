// An `/api/v1` refusal: `{error: {code, status, message, details: [{reason, metadata}]}}` (AIP-193).

export interface Refusal {
  /** The server's wording; null when the body carries none. */
  message: string | null;
  /** The cause, such as `STALE_EDIT`; empty when the body names none. */
  reason: string;
  /** The skill that satisfies it, empty when none. */
  skill: string;
}

export async function refusalOf(response: Response): Promise<Refusal> {
  const body = (await response.json().catch(() => null)) as {
    error?: { message?: string; details?: { reason?: string; metadata?: { skill?: string } }[] };
  } | null;
  const detail = body?.error?.details?.[0];
  return {
    message: body?.error?.message ?? null,
    reason: detail?.reason ?? "",
    skill: detail?.metadata?.skill ?? "",
  };
}

/** The server's wording in a refusal body already read; "" when it holds none. */
export const messageOf = (body: unknown): string =>
  (body as { error?: { message?: string } } | null)?.error?.message ?? "";
