export const exclaim = (text: string): string => `${text}!`;

export function shout(text: string): string {
  return exclaim(text.toUpperCase());
}

function whisper(text: string): string {
  return text.toLowerCase();
}
