import { format } from "./format";

export class Greeter {
  constructor(private name: string) {}

  greet(): string {
    return this.decorate(this.name);
  }

  private decorate(text: string): string {
    return format(text);
  }
}
