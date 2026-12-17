import { type ThemePreference, useTheme } from "../theme";

const OPTIONS: { value: ThemePreference; label: string }[] = [
  { value: "light", label: "Light" },
  { value: "dark", label: "Dark" },
  { value: "system", label: "System" },
];

/**
 * Light / Dark / System. A native radio group: arrow keys move and select, Tab enters and leaves it,
 * and screen readers announce "Theme, radio group". The checked option is marked with a tick and a
 * fill, so it never relies on colour alone, and keyboard focus shows the app's accent outline.
 */
export function ThemeSelector() {
  const { preference, resolved, setPreference } = useTheme();
  return (
    <fieldset className="relative min-w-0">
      <legend className="label mb-1.5">Theme</legend>
      <div className="flex">
        {OPTIONS.map((option) => (
          <label
            key={option.value}
            className="group relative flex-1 cursor-pointer select-none border border-line px-2.5 py-1.5 text-center text-xs font-semibold text-muted transition-colors not-first:-ml-px hover:text-ink has-checked:z-10 has-checked:border-accent has-checked:bg-accent has-checked:text-accent-ink has-focus-visible:z-20 has-focus-visible:outline-2 has-focus-visible:outline-offset-2 has-focus-visible:outline-accent"
          >
            <input
              type="radio"
              name="theme"
              value={option.value}
              checked={preference === option.value}
              onChange={() => setPreference(option.value)}
              className="sr-only"
            />
            <span aria-hidden="true" className="mr-1 hidden group-has-checked:inline">
              ✓
            </span>
            {option.label}
          </label>
        ))}
      </div>
      {/* Visually hidden on small screens to keep the top bar compact; still announced to screen readers. */}
      <p aria-live="polite" className="label mt-1.5 font-normal max-lg:sr-only">
        {preference === "system" ? `Following your system: ${resolved}` : `Showing ${resolved}, whatever your system prefers`}
      </p>
    </fieldset>
  );
}
