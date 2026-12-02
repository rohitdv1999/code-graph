import { shout } from "@lib/strings";

function label(text: string): string {
  return shout(text);
}

export function Badge(props: { text: string }) {
  return <span>{label(props.text)}</span>;
}
