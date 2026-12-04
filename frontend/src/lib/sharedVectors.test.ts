// QA-5 (Q-16): regler, der findes i både backend og frontend, læser samme testvektorer som backend/tests/test_shared_vectors.py
// (shared/testvectors/rules.json). Uenighed = den ene side er ændret uden den anden.
import { describe, expect, it } from 'vitest';
import vectors from '../../../shared/testvectors/rules.json';
import { MAX_EXPRESSION_LENGTH, evalExpression, expressionError } from './expression';
import { rationale } from './tagAlarm';

describe('delte testvektorer: udtryk (expression.ts)', () => {
  for (const c of vectors.expression.eval) {
    it(`${c.src} @ ${c.x}`, () => {
      const got = evalExpression(c.src, c.x);
      if (c.expect === null) expect(got).toBeNull();
      else expect(got).toBeCloseTo(c.expect, 9);
    });
  }
  for (const src of vectors.expression.invalid) it(`ugyldigt: ${src}`, () => expect(expressionError(src)).not.toBe(''));
  it('for langt', () => {
    expect(vectors.expression.too_long).toBe(MAX_EXPRESSION_LENGTH + 1);
    expect(expressionError('1'.repeat(vectors.expression.too_long))).not.toBe('');
  });
});

describe('delte testvektorer: rationalisering (tagAlarm.ts)', () => {
  const form = (consequence: string, responseMin = '') => ({ consequence, action: '', responseMin });
  for (const [i, c] of vectors.rationale_text.cases.entries()) {
    it(`tekst #${i}`, () => {
      const text = 'input' in c ? (c.input as string) : (c.repeat as string).repeat(c.count as number);
      if (c.expect === 'error') expect(() => rationale(form(text))).toThrow();
      else expect(rationale(form(text)).alarm_consequence).toBe(c.expect_same ? text : c.expect);
    });
  }
  for (const v of vectors.rationale_minutes.valid) it(`svartid ${v} gyldig`, () => expect(rationale(form('', String(v))).alarm_response_min).toBe(v));
  for (const v of vectors.rationale_minutes.invalid) it(`svartid ${v} ugyldig`, () => expect(() => rationale(form('', String(v)))).toThrow());
});
