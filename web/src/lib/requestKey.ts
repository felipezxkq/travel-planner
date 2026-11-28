/**
 * A random key identifying one booking attempt (one opening of the booking dialog). Sending the
 * same key again returns the booking already created instead of creating a second one.
 */
export function newRequestKey(): string {
  const bytes = new Uint8Array(16);
  crypto.getRandomValues(bytes);
  return Array.from(bytes, (byte) => byte.toString(16).padStart(2, "0")).join("");
}
