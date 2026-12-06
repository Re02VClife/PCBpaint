/** WorkflowService：只读工作流节点 + 映射校验；不暴露模型/内部路径。 */
import { readFile, readdir } from 'node:fs/promises'
import { basename, join } from 'node:path'

const INPUT_WHITELIST = new Set([
  'seed', 'noise_seed', 'steps', 'resolution', 'width', 'height',
  'text', 'value', 'filename_prefix', 'sampler_name', 'cfg', 'denoise',
])

function pickInputs(inputs) {
  const out = {}
  if (!inputs || typeof inputs !== 'object') return out
  for (const [key, value] of Object.entries(inputs)) {
    if (!INPUT_WHITELIST.has(key)) continue
    if (typeof value === 'string' || typeof value === 'number' || typeof value === 'boolean') {
      out[key] = key === 'value' && typeof value === 'string' && value.length > 160
        ? `${value.slice(0, 160)}…`
        : value
    }
  }
  return out
}

async function readJson(path) {
  return JSON.parse(await readFile(path, 'utf8'))
}

export class WorkflowService {
  constructor(config) {
    this.config = config
    this.dir = config.workflowsDir
  }

  async mapping() {
    const path = join(this.dir, 'node_mapping.json')
    return readJson(path)
  }

  /** 返回工作流白名单节点树 + 映射校验结果。 */
  async list() {
    let files = []
    try {
      files = (await readdir(this.dir)).filter((name) => name.endsWith('.json') && name !== 'node_mapping.json')
    } catch {
      files = []
    }
    const mapping = await this.mapping().catch(() => null)
    const workflows = []
    for (const file of files) {
      let raw
      try {
        raw = await readJson(join(this.dir, file))
      } catch (error) {
        workflows.push({ id: basename(file, '.json'), file, nodes: [], valid: false, errors: [`解析失败：${error.message}`] })
        continue
      }
      const nodes = Object.entries(raw)
        .filter(([id]) => /^\d+$/.test(id))
        .map(([id, node]) => ({
          id,
          class_type: String(node?.class_type ?? ''),
          title: String(node?._meta?.title ?? ''),
          inputs: pickInputs(node?.inputs),
        }))
      const errors = []
      if (mapping) {
        for (const key of ['prompt_node', 'seed_node', 'output_node', 'resolution_node']) {
          if (mapping[key] && !nodes.some((n) => n.id === String(mapping[key]))) {
            errors.push(`node_mapping.${key} 指向不存在的节点 ${mapping[key]}`)
          }
        }
        for (const id of mapping.image_input_nodes ?? []) {
          if (!nodes.some((n) => n.id === String(id))) errors.push(`image_input_nodes 指向不存在的节点 ${id}`)
        }
      }
      workflows.push({ id: basename(file, '.json'), file, nodes, valid: errors.length === 0, errors })
    }
    return {
      mapping: mapping
        ? {
            prompt_node: mapping.prompt_node,
            seed_node: mapping.seed_node,
            image_input_nodes: mapping.image_input_nodes,
            output_node: mapping.output_node,
            resolution_node: mapping.resolution_node,
          }
        : null,
      workflows,
    }
  }
}
