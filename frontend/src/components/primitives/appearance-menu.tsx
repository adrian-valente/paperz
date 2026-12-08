/**
 * The Appearance item of the user menu (A11, slides 10 and 13): "Appearance" over a
 * Light / Dark / Auto segmented control, the current choice raised; under Auto the theme in
 * effect is named ("System: Dark"). Render it inside a `DropdownMenuContent`: each segment is a
 * `menuitemradio`, so the menu's arrow keys reach it, and choosing one keeps the menu open so
 * the change can be seen (and undone) in place.
 */

import { Contrast, Moon, Sun, type LucideIcon } from "lucide-react";
import { DropdownMenu as DropdownMenuPrimitive } from "radix-ui";
import { useId } from "react";

import { parseThemePreference, useTheme, type ThemePreference } from "@/lib/theme";
import { cn } from "@/lib/utils";

const OPTIONS: ReadonlyArray<{ value: ThemePreference; label: string; Icon: LucideIcon }> = [
  { value: "light", label: "Light", Icon: Sun },
  { value: "dark", label: "Dark", Icon: Moon },
  { value: "auto", label: "Auto", Icon: Contrast },
];

export function AppearanceMenuGroup({ className }: { className?: string }) {
  const { preference, resolved, setPreference } = useTheme();
  const labelId = useId();
  return (
    <DropdownMenuPrimitive.Group aria-labelledby={labelId} className={cn("px-2 pt-1.5 pb-2", className)}>
      <div className="mb-1.5 flex items-baseline justify-between gap-2 text-xs text-ink-2">
        <span id={labelId}>Appearance</span>
        {preference === "auto" && <span>System: {resolved === "dark" ? "Dark" : "Light"}</span>}
      </div>
      <DropdownMenuPrimitive.RadioGroup
        value={preference}
        onValueChange={(value) => setPreference(parseThemePreference(value))}
        className="flex gap-0.5 rounded-sm bg-surface-sunk p-0.5"
      >
        {OPTIONS.map(({ value, label, Icon }) => (
          <DropdownMenuPrimitive.RadioItem
            key={value}
            value={value}
            onSelect={(event) => event.preventDefault()}
            className={cn(
              "flex h-[26px] flex-1 cursor-default items-center justify-center gap-1.5 rounded-[6px] text-[0.78125rem] text-ink-2 outline-none select-none",
              "transition-colors duration-(--duration-fast) data-[highlighted]:text-ink data-[highlighted]:ring-2 data-[highlighted]:ring-ring/40",
              "data-[state=checked]:bg-surface data-[state=checked]:font-[560] data-[state=checked]:text-ink data-[state=checked]:shadow-sm",
            )}
          >
            <Icon aria-hidden className="size-3 shrink-0" />
            {label}
          </DropdownMenuPrimitive.RadioItem>
        ))}
      </DropdownMenuPrimitive.RadioGroup>
    </DropdownMenuPrimitive.Group>
  );
}
