// Expected verdicts from @blazephoenix/sdk executionCheck at 4b47e46 (src/checks.ts, unmodified copy).
// Regenerate: copy @blazephoenix/sdk src/checks.ts next to this file as checks.ts, then
//   node --experimental-strip-types tests/fixtures/exec-check-vectors.gen.ts > tests/fixtures/exec-check-vectors.json
import { executionCheck, HARD_IMPACT_BPS } from './checks.ts';
type V = { pvNetOut: string; net: string | null; tol: number; canExecute: boolean; samePath: boolean; why: string };
const B = 2n ** 127n;
const N = 5n * 2n ** 124n; // a multiple of 5 near 2^127: N/5 is exact
const cases: V[] = [
  ['12000', '10000', 50, 'hard line exactly (2000 bps): inclusive'],
  ['11999', '10000', 50, 'one unit below the hard line'],
  ['12001', '10000', 50, 'one unit above the hard line'],
  ['20101', '20000', 50, '50.5 bps above a 50 bps tolerance: truncation must not hide it'],
  ['20100', '20000', 50, 'exactly the tolerance: ok'],
  ['20099', '20000', 50, 'below the tolerance'],
  ['19899', '20000', 50, '-50.5 bps: below the tolerance by half a bp'],
  ['19900', '20000', 50, '-50 bps exactly: ok'],
  ['10000', '10000', 0, 'no gap, zero tolerance'],
  ['100000001', '100000000', 0, '0.0001 bps above with zero tolerance: reported 0, still caution'],
  ['99999999', '100000000', 0, '0.0001 bps below with zero tolerance: reported 0, still caution'],
  ['8000', '10000', 50, '-2000 bps: the hard line is one-sided'],
  ['2', '1', 50, 'dust: 10000 bps above'],
  [(2n * B).toString(), B.toString(), 50, 'uint128-scale amounts: 10000 bps'],
  [(N + N / 5n).toString(), N.toString(), 50, 'uint128-scale amounts: exactly the hard line'],
  [(N + N / 5n - 1n).toString(), N.toString(), 50, 'uint128-scale amounts: one unit below the hard line'],
].map(([p, n, t, why]) => ({ pvNetOut: p as string, net: n as string, tol: t as number, canExecute: true, samePath: true, why: why as string }));
cases.push({ pvNetOut: '20101', net: '20000', tol: 50, canExecute: true, samePath: false, why: 'different path: note suffix' });
cases.push({ pvNetOut: '1000', net: null, tol: 50, canExecute: true, samePath: true, why: 'dry-run reverted, preview executes' });
cases.push({ pvNetOut: '1000', net: null, tol: 50, canExecute: false, samePath: true, why: 'dry-run reverted, preview blocked' });
const out = cases.map((c) => {
  const x = c.net === null ? { reverted: true as const } : { net: BigInt(c.net), samePath: c.samePath };
  const r: any = executionCheck({ netOut: BigInt(c.pvNetOut), canExecute: c.canExecute } as any, x, c.tol);
  return { ...c, expect: { verdict: r.verdict, gapBps: r.gapBps ?? null, note: r.note } };
});
console.log(JSON.stringify({
  _doc: 'Execution check vectors (preview vs dry-run). Expected values were produced by @blazephoenix/sdk executionCheck at 4b47e46 (src/checks.ts), not by this plugin. The same file is meant to pin the SDK side.',
  hardImpactBps: HARD_IMPACT_BPS, cases: out }, null, 1));
