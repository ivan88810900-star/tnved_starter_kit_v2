export type Selection = { draftId: string; line: number };

export function readSelection(value: unknown): Selection | undefined {
  if (!value || typeof value !== 'object' || !('draftId' in value) || !('line' in value)) return;
  if (typeof value.draftId === 'string' && /^[a-f0-9]{32}$/.test(value.draftId)
      && typeof value.line === 'number' && Number.isSafeInteger(value.line) && value.line > 0) {
    return {draftId: value.draftId, line: value.line};
  }
}
