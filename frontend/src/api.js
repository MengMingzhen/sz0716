const base = '/api/support'

async function checked(response) {
  if (response.ok) return response
  const error = await response.json().catch(() => ({}))
  const detail = error.detail ?? error.message ?? error.error
  const message = typeof detail === 'string' ? detail : detail?.message
  if (response.status === 401) window.dispatchEvent(new Event('session-expired'))
  if (response.status === 403 && message === '当前角色无此权限') window.dispatchEvent(new Event('session-role-changed'))
  throw Object.assign(new Error(message || (response.status === 422 ? '请检查填写的字段。' : '请求未完成，请稍后重试。')), { status: response.status })
}

function options(body) {
  return body === undefined ? {} : {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(body),
  }
}

export async function api(path, body) {
  const response = await checked(await fetch(base + path, options(body)))
  return response.status === 204 ? null : response.json()
}

export async function chatTurn(path, body, onDelta) {
  if (!body.stream) return api(path, body)
  const response = await checked(await fetch(base + path, options(body)))
  if (!response.headers.get('content-type')?.includes('text/event-stream')) return response.json()
  const reader = response.body.pipeThrough(new TextDecoderStream()).getReader()
  let buffer = ''
  let answer
  function event(block) {
    const lines = block.split(/\r?\n/)
    const name = lines.find(line => line.startsWith('event:'))?.slice(6).trim()
    const raw = lines.filter(line => line.startsWith('data:')).map(line => line.slice(5).trimStart()).join('\n')
    if (!raw) return
    const data = JSON.parse(raw)
    if (name === 'delta') onDelta(data.text || '')
    if (name === 'done') answer = data
    if (name === 'error') throw new Error(data.message || data.detail || '回复中断，请重试。')
  }
  try {
    for (;;) {
      const {value, done} = await reader.read()
      buffer += value || ''
      let separator
      while ((separator = /\r?\n\r?\n/.exec(buffer))) {
        event(buffer.slice(0, separator.index))
        buffer = buffer.slice(separator.index + separator[0].length)
      }
      if (done) break
    }
    if (buffer.trim()) event(buffer)
  } finally { reader.releaseLock() }
  if (!answer) throw new Error('回复中断，请重试以取回本次结果。')
  return answer
}

export const rows = value => Array.isArray(value) ? value : value?.items || []
export const key = () => crypto.randomUUID()
export const dateLabel = value => {
  if (!value) return ''
  const d = new Date(value)
  return Number.isNaN(+d) ? String(value) : new Intl.DateTimeFormat('zh-CN', {
    month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit', hour12: false,
  }).format(d)
}
export const types = {hotel:'酒店', scenic:'景区', flight:'航班', train:'火车', bus:'汽车', transfer:'接送'}
export const kinds = {refund:'退款', service:'售后', complaint:'投诉', invoice:'发票', handoff:'转人工'}
export const ticketState = { open:'待受理', claimed:'处理中', closed:'已结单' }
export const refundState = {pending:'退款待审核',approved:'已批准 · 待模拟打款',rejected:'退款已驳回',success:'已模拟到账'}
export function statusOf(ticket, traveler) {
  if (ticket.refund) return refundState[ticket.refund.status] || ticket.refund.status
  if (traveler && ticket.kind === 'refund') return '退款处理中'
  return ticketState[ticket.status] || ticket.status
}
const fields = {
  order_id:'订单 ID',order_no:'订单号',order:'订单',item_id:'订单明细 ID',order_item_id:'订单明细 ID',product_id:'产品 ID',
  product_type:'产品类型',product:'产品',date:'日期',check_in:'入住日期',check_out:'退房日期',reason:'原因',refund_reason:'退款原因',
  refund_type:'退款类型',amount:'申请金额',requested_amount:'申请金额',remaining:'剩余可退金额',title:'标题',description:'问题描述',
  invoice_title:'发票抬头',email:'邮箱',name:'名称',status:'状态',user_text:'旅客原话',utterance:'旅客原话',original_text:'旅客原话',
  slots:'已收集字段',confirmed:'已确认信息',results:'查询结果',pending:'待办事项',todo:'待办事项',history:'历史消息',
  query:'问题',source:'来源',intent:'意图',fields:'字段',kind:'类型',context:'上下文',active:'在办流程',user_id:'旅客 ID',
  order_item:'订单明细', evidence:'依据', ticket_id:'工单 ID',refund_request_id:'退款申请 ID',order_item_name:'明细名称',
}
export const fieldName = name => fields[name] || name
export function formatValue(value) {
  if (value == null || value === '') return '—'
  if (Array.isArray(value)) return value.map(formatValue).join('、')
  if (typeof value === 'object') return Object.entries(value).map(([k,v]) => fieldName(k) + ' · ' + formatValue(v)).join('\n')
  return String(value)
}
