import type { InputHTMLAttributes, ReactNode } from "react";
import { Text } from "./Text";

interface CheckboxProps
  extends Omit<InputHTMLAttributes<HTMLInputElement>, "type" | "className"> {
  label: ReactNode;
}

/**
 * A native checkbox with its label. The box takes the theme's accent, not the
 * browser's default blue, and the whole row is the click target.
 */
export function Checkbox({ label, ...input }: CheckboxProps) {
  return (
    <label className="flex items-center gap-2 cursor-pointer">
      <input
        type="checkbox"
        className="w-4 h-4 accent-app-accent focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-app-ring"
        {...input}
      />
      <Text variant="prose" as="span">
        {label}
      </Text>
    </label>
  );
}
