/** Client-side checks of a new password (setup, invite signup), one message per field. */

import { MIN_PASSWORD_LENGTH } from "@/lib/password";

export interface PasswordErrors {
  /** Under the password field. */
  password?: string;
  /** Under the "Repeat password" field. */
  confirm?: string;
}

export function validateNewPassword(password: string, confirm: string): PasswordErrors {
  if (password.length < MIN_PASSWORD_LENGTH) {
    return { password: `Password must be at least ${MIN_PASSWORD_LENGTH} characters.` };
  }
  if (password !== confirm) return { confirm: "Passwords do not match." };
  return {};
}
