import { Greeter } from "./greeter";
import { shout as yell } from "@lib/strings";
import { double, triple as thrice } from "./math";

export function run(name: string): string {
  const greeter = new Greeter(name);
  return yell(greeter.greet()) + double(2) + thrice(1);
}
