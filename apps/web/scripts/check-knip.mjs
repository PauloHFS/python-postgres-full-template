// @ts-check
/**
 * Gate do knip em modo BASELINE VERSIONADO.
 *
 * O passivo atual (achados que já existiam quando o gate entrou) fica em
 * `knip-baseline.json`. O gate REPROVA só quando aparece achado NOVO — assim a
 * PR não precisa de uma faxina prévia para entrar, e o passivo não cresce.
 *
 * Achado que sumiu é aceito (o baseline pode encolher); ele é listado no stdout
 * para que alguém remova a entrada do baseline no próximo toque.
 */
import { execFileSync } from 'node:child_process'
import { readFileSync, writeFileSync } from 'node:fs'
import { dirname, resolve } from 'node:path'
import { fileURLToPath } from 'node:url'

const here = dirname(fileURLToPath(import.meta.url))
const root = resolve(here, '..')
const baselinePath = resolve(root, 'knip-baseline.json')

const KINDS = [
  'files',
  'dependencies',
  'devDependencies',
  'optionalPeerDependencies',
  'unlisted',
  'binaries',
  'unresolved',
  'exports',
  'types',
  'enumMembers',
  'duplicates',
  'catalog',
]

/** Achata o relatório do knip em um conjunto estável de chaves comparáveis. */
function flatten(report) {
  const keys = new Set()
  for (const file of report.files ?? []) keys.add(`file:${file}`)
  for (const issue of report.issues ?? []) {
    const file = issue.file
    for (const kind of KINDS) {
      const value = issue[kind]
      if (!value) continue
      if (Array.isArray(value)) {
        for (const item of value) {
          keys.add(`${kind}:${file}:${typeof item === 'string' ? item : item.name}`)
        }
      } else if (typeof value === 'object') {
        for (const name of Object.keys(value)) keys.add(`${kind}:${file}:${name}`)
      }
    }
  }
  return keys
}

function runKnip() {
  let out
  try {
    out = execFileSync(
      process.execPath,
      ['node_modules/knip/dist/cli.js', '--reporter', 'json', '--no-progress'],
      { cwd: root, encoding: 'utf8', maxBuffer: 32 * 1024 * 1024 },
    )
  } catch (err) {
    // knip sai com código != 0 quando encontra achados; o JSON vem em stdout.
    out = err.stdout
    if (!out) {
      console.error('knip falhou sem produzir saída JSON:')
      console.error(err.stderr ?? err.message)
      process.exit(1)
    }
  }
  return JSON.parse(out)
}

const report = runKnip()
const current = flatten(report)

if (process.argv.includes('--write-baseline')) {
  writeFileSync(baselinePath, `${JSON.stringify([...current].sort(), null, 2)}\n`)
  console.log(`baseline gravado com ${current.size} achado(s) em ${baselinePath}`)
  process.exit(0)
}

let baseline = []
try {
  baseline = JSON.parse(readFileSync(baselinePath, 'utf8'))
} catch {
  console.error(
    `baseline ausente ou inválido em ${baselinePath}.\n` +
      'Rode `npm run knip:baseline` para gerar o passivo inicial (isto é um ato de revisão, não automático).',
  )
  process.exit(1)
}

const known = new Set(baseline)
const novos = [...current].filter((k) => !known.has(k)).sort()
const sumiram = baseline.filter((k) => !current.has(k)).sort()

if (sumiram.length > 0) {
  console.log(`${sumiram.length} achado(s) do baseline não aparecem mais (bom sinal):`)
  for (const k of sumiram) console.log(`  - ${k}`)
  console.log('Remova-os de knip-baseline.json no próximo toque neste módulo.\n')
}

if (novos.length > 0) {
  console.error(`${novos.length} achado(s) NOVO(s) de código/dependência sem uso:`)
  for (const k of novos) console.error(`  + ${k}`)
  console.error('\nRemova o código/dependência, ou justifique no baseline com um commit explícito.')
  process.exit(1)
}

console.log(`knip: nenhum achado novo (${current.size} conhecidos no baseline).`)
