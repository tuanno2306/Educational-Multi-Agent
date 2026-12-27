type Guard = () => Promise<boolean>;
const guards = new Set<Guard>();

export function registerNavigationGuard(next: Guard): () => void {
  guards.add(next);
  return () => { guards.delete(next); };
}

export async function canNavigate(): Promise<boolean> {
  for (const guard of Array.from(guards)) {
    if (!(await guard())) return false;
  }
  return true;
}
