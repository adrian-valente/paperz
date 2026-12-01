/** IANA timezones offered by the review-schedule select (the contract validates against `zoneinfo`). */
export function timezones(): string[] {
  try {
    return Intl.supportedValuesOf("timeZone");
  } catch {
    // Very old runtimes without full ICU: the common defaults (the contract default included).
    return ["UTC", "Europe/Paris", "Europe/London", "America/New_York", "America/Los_Angeles", "Asia/Tokyo"];
  }
}
