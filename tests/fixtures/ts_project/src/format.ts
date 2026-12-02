import { Greeter } from "./greeter";

export function format(text: string): string {
  return text.trim();
}

export function describe(greeter: Greeter): string {
  return format(greeter.greet());
}
