type Guard = () => Promise<boolean>;
let guard: Guard | null = null;

export function registerNavigationGuard(next: Guard): () => void {
  guard = next;
  return () => { if (guard === next) guard = null; };
}

export async function canNavigate(): Promise<boolean> {
  return guard ? guard() : true;
}
