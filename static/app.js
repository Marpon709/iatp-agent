import {createTripMap, MODES} from './map.js'

const by = selector => document.querySelector(selector)
const form = by('.composer'), input = by('.composer input'), send = by('.composer button'), log = by('#log')
const table = by('table'), trace = by('#trace'), status = by('#status')
const live = document.body.dataset.mode === 'live'
const labels = {
  parse:'解析需求', check:'检查参数', route:'查询路线', budget:'判断预算', replan:'比较备选',
  report:'汇总推荐', explain:'生成解读', history:'查询历史', plan:'规划通勤', unsupported:'范围外',
}
const examples = [
  ['地铁 · 500 克', '我今天想坐地铁上下班，希望全天的交通碳排放控制在500克以内。'],
  ['换成公交', '换成公交呢？'],
  ['选择最快', '不限碳预算，选择最快的方式'],
  ['查询历史', '查询历史'],
]
let assets = {modes:[], demoStops:{}, spaceStops:null}
let slots = {}, busy = false, scene = 'demo', mode = live ? null : 'bus', stops = {}, picking = null
let spatialSlots = {}, analysis = null, spatialBusy = false, revision = 0
const spatialFields = {
  departure:'#departure', arrival:'#arrival', mode:'#spatial-mode', category:'#category',
  stay_min:'#stay-min', limit:'#spatial-limit',
}

const tripMap = createTripMap({
  container:by('#map'), caption:by('#map-caption'), sourceLabel:by('#map-source'),
  onAssets(next) {
    assets = next
    syncMap()
  },
  onPick(key, coordinates) {
    if (busy || scene !== 'custom') return
    invalidateSpatial()
    stops = {...stops, [key]:coordinates}
    picking = null
    syncMap()
  },
})

function message(text, style = '') {
  const article = document.createElement('article')
  article.textContent = text
  article.className = style
  log.append(article)
  log.scrollTop = log.scrollHeight
}

function clearResults() {
  table.hidden = trace.hidden = true
  by('tbody').replaceChildren()
  trace.replaceChildren()
  by('#result-source').textContent = ''
  by('#budget').textContent = '提交规划需求后显示本轮结果。'
  by('#trace-hint').textContent = '请求完成后显示实际节点和工具调用。'
}

function renderControls() {
  const points = scene === 'custom' ? stops : scene === 'space' ? assets.spaceStops : assets.demoStops
  for (const key of ['origin', 'destination']) {
    const coordinate = points?.[key]
    by('#' + key + '-value').textContent = coordinate ? coordinate.map(value => value.toFixed(6)).join(', ') : '未选择'
    const pick = by('#pick-' + key)
    pick.disabled = busy
    pick.setAttribute('aria-pressed', String(picking === key))
    by('#clear-' + key).disabled = busy || !coordinate
  }
  by('#point-hint').textContent = picking ? '点击地图设置' + (picking === 'origin' ? '出发地。' : '目的地。')
    : scene === 'custom' ? '当前为自定义坐标预览。' : scene === 'space' ? '当前为活动空间样例地点。' : '当前为固定通勤样例地点。'
  by('#space-sample').disabled = busy || !assets.spaceStops
  by('#space-sample').setAttribute('aria-pressed', String(scene === 'space'))
  by('#restore').disabled = by('#reset').disabled = busy
  input.disabled = send.disabled = busy || spatialBusy || scene === 'space'
  input.placeholder = scene === 'custom' ? '例如 下午五点出发，七点前到，购物半小时'
    : scene === 'demo' ? '输入交通方式或全天碳预算' : '恢复通勤样例后可继续对话'
  send.textContent = busy || spatialBusy ? '处理中' : '发送'
  for (const button of by('#chips').children) button.disabled = busy || scene !== 'demo'
  by('#chips').hidden = scene !== 'demo'
  by('#spatial-params').hidden = scene !== 'custom'
  for (const button of document.querySelectorAll('[data-goal]')) button.disabled = spatialBusy
  for (const [key, selector] of Object.entries(spatialFields)) {
    by(selector).value = spatialSlots[key] ?? ''
  }

  for (const button of by('#route-modes').children) {
    button.disabled = busy
    button.setAttribute('aria-pressed', String(button.dataset.mode === mode))
  }
  for (const button of table.querySelectorAll('button')) button.disabled = busy
}

function syncMap(shouldFit = true) {
  const bar = by('#route-modes')
  const visibleModes = scene === 'demo' ? assets.modes : []
  if (Array.from(bar.children).map(button => button.dataset.mode).join() !== visibleModes.join()) {
    bar.replaceChildren(...visibleModes.map(key => {
      const button = document.createElement('button')
      button.type = 'button'
      button.dataset.mode = key
      button.textContent = MODES[key]
      button.onclick = () => previewMode(key)
      return button
    }))
  }
  renderControls()
  tripMap.setView({scene, mode, stops, picking, analysis}, shouldFit)
}

function previewMode(key) {
  if (busy || scene !== 'demo' || !assets.modes.includes(key)) return
  mode = key
  syncMap()
}

function renderTrace(events) {
  for (const event of events) {
    const li = document.createElement('li')
    const prefix = {intent:'需求', tool:'工具', node:'节点', discovery:'连接', decision:'分支'}
    const args = event.args || {}
    const details = [prefix[event.kind], labels[event.name] || event.name]
    if (event.detail) details.push(event.detail)
    if ('mode' in args) details.push(args.mode ? MODES[args.mode] : '任意方式')
    if ('limit' in args) details.push(args.limit == null ? '预算不限' : '预算 ' + args.limit + ' 克')
    if ('limit_g' in args) details.push(args.carbon_g + ' / ' + args.limit_g + ' 克')
    trace.append(Object.assign(li, {textContent:details.join(' · ')}))
  }
  trace.hidden = !events.length
  by('#trace-hint').textContent = events.length ? '按执行顺序显示' : '本轮没有执行记录。'
}

function showResult(data) {
  const rows = data.rows || []
  const limit = data.slots.limit
  if (rows.length) {
    by('#budget').textContent = limit == null ? '全天碳预算不限' : '全天碳预算 ' + limit + ' 克'
    for (const row of rows) {
      const tr = by('tbody').insertRow()
      const best = row.mode === data.result.recommended
      if (best) tr.className = 'best'
      const modeLabel = MODES[row.mode] + (row.fallback ? '（有回退）' : '') + (best ? ' · 推荐' : '')
      const cell = tr.insertCell()
      if (row.dataset === 'iatp_sample' && assets.modes.includes(row.mode)) {
        const button = document.createElement('button')
        button.type = 'button'
        button.textContent = modeLabel
        button.onclick = () => previewMode(row.mode)
        cell.append(button)
      } else {
        cell.textContent = modeLabel
      }
      const compliance = limit == null ? '不限' : row.ok ? '达标' : '超预算'
      for (const value of [row.totalTravelMin + ' 分钟', row.totalDistanceKm + ' km',
        row.totalCarbonG + ' 克', compliance]) tr.insertCell().textContent = value
    }
    table.hidden = false
    by('#result-source').textContent = rows[0].source === 'demo'
      ? rows[0].dataset === 'iatp_sample' ? '来源 · 本机 IATP 固定通勤预计算。'
        : '来源 · 仓库自建演示指标，仅用于验证流程。'
      : '来源 · IATP HTTP 计算。本阶段地图仅展示独立的预计算预览。'
    mode = rows[0].dataset === 'iatp_sample' ? data.result.recommended : null
  }
  renderTrace(data.trace)
  syncMap()
}

function invalidateSpatial() {
  revision += 1
  spatialBusy = false
  analysis = null
  by('#spatial-result').hidden = true
  by('#spatial-result').replaceChildren()
  clearResults()
  if (scene === 'custom') {
    status.textContent = '可以提交下一次空间规划。'
    by('#budget').textContent = '等待当前条件的计算结果。'
  }
}

function changeScene(next) {
  invalidateSpatial()
  scene = next
  slots = {}
  spatialSlots = {}
  stops = {}
  picking = null
  mode = scene === 'demo' && !live ? 'bus' : null
  input.value = ''
  log.replaceChildren()
  clearResults()
  by('.execution').open = false
  if (scene === 'demo') {
    status.textContent = '等待输入'
    message('告诉我交通方式或全天碳预算。指定方式超出预算时，我会比较其他方式。')
  } else if (scene === 'custom') {
    status.textContent = '可填写条件或用自然语言规划。'
    by('#budget').textContent = '等待当前条件的计算结果。'
  } else {
    status.textContent = '恢复通勤样例后可继续对话。'
    by('#budget').textContent = '空间样例仅展示地图图层。'
  }
  syncMap()
}

for (const key of ['origin', 'destination']) {
  by('#pick-' + key).onclick = () => {
    if (scene !== 'custom') changeScene('custom')
    invalidateSpatial()
    picking = picking === key ? null : key
    syncMap(false)
  }
  by('#clear-' + key).onclick = () => {
    if (scene !== 'custom') changeScene('custom')
    invalidateSpatial()
    stops = {...stops, [key]:null}
    picking = null
    syncMap()
  }
}
for (const [key, selector] of Object.entries(spatialFields)) {
  by(selector).onchange = event => {
    const {type, value} = event.target
    if (type === 'number' && !event.target.checkValidity()) {
      event.target.reportValidity()
      return
    }
    spatialSlots[key] = value === '' ? null : type === 'number' ? Number(value) : value
    invalidateSpatial()
    syncMap(false)
  }
}
for (const button of document.querySelectorAll('[data-goal]')) {
  button.onclick = () => runSpatial(null, button.dataset.goal)
}
for (const [label, text] of examples) {
  const button = document.createElement('button')
  button.type = 'button'
  button.textContent = label
  button.onclick = () => { input.value = text; form.requestSubmit() }
  by('#chips').append(button)
}
by('#space-sample').onclick = () => changeScene(scene === 'space' ? 'demo' : 'space')
by('#restore').onclick = by('#reset').onclick = () => { changeScene('demo'); input.focus() }

function showSpatialResult(result) {
  spatialSlots = result.slots
  analysis = result
  message(result.answer)
  if (result.notice) message(result.notice)
  if (result.explanation && !result.answer.includes(result.explanation)) message(result.explanation, 'explanation')
  renderTrace(result.trace)
  const box = by('#spatial-result')
  const route = result.recommendation?.route || result.route
  if (route) {
    const line = document.createElement('p')
    line.textContent = route.totalTravelMin + ' 分钟 · ' + route.totalDistanceKm + ' 公里 · ' +
      route.totalCarbonG + ' 克' + (route.fallback ? ' · 有路线回退' : '')
    if (route.time_ok != null) line.textContent += route.time_ok ? ' · 时间达标' : ' · 超出时间窗口'
    if (route.carbon_ok != null) line.textContent += route.carbon_ok ? ' · 碳预算达标' : ' · 超出碳预算'
    box.append(line)
  }
  if (result.checked?.length) {
    const labels = {feasible:'时间与已设预算达标', time:'超出时间窗口', budget:'超出碳预算',
      fallback:'路线回退', unverified:'未能复核'}
    const list = document.createElement('ul')
    for (const {point, status:outcome, route:checkedRoute} of result.checked) {
      const item = document.createElement('li')
      item.textContent = point.name + ' · ' + labels[outcome] + (checkedRoute
        ? ' · 含停留 ' + checkedRoute.total_with_stay_min + ' 分钟 · ' + checkedRoute.totalCarbonG + ' 克' : '')
      list.append(item)
    }
    box.append(list)
  }
  if (result.space) {
    const count = result.space.pois.filter(point => point.type === spatialSlots.category).length
    const line = document.createElement('p')
    line.textContent = count + ' 个范围内候选，地图设施点保留预筛选身份。'
    box.append(line)
  }
  if (route || result.space) {
    const source = result.cached ? 'IATP 空间计算缓存' : 'IATP 计算结果'
    by('#result-source').textContent = source +
      (result.space?.source?.routeSource ? ' · 空间基线 ' + result.space.source.routeSource : '')
    by('#budget').textContent = '本段碳预算 ' + (spatialSlots.limit == null ? '未设置' : spatialSlots.limit + ' 克')
  }
  box.hidden = !box.children.length
  syncMap()
}

async function runSpatial(text, goal = spatialSlots.goal || 'analyze_space') {
  if (spatialBusy || scene !== 'custom') return
  const invalid = document.querySelector('#spatial-params input:invalid')
  if (invalid) return invalid.reportValidity()
  invalidateSpatial()
  const turn = revision
  const current = () => turn === revision && scene === 'custom'
  spatialBusy = true
  picking = null
  syncMap(false)
  if (text) message(text, 'user')
  status.textContent = '正在提交空间规划…'
  try {
    const response = await fetch('/spatial', {method:'POST', headers:{'Content-Type':'application/json'},
      body:JSON.stringify({text, slots:{...spatialSlots, origin:stops.origin, destination:stops.destination, goal}})})
    const submitted = await response.json()
    if (!current()) return
    if (!response.ok) throw Error(submitted.answer)
    while (current()) {
      const poll = await fetch('/spatial/jobs/' + submitted.jobId)
      const job = await poll.json()
      if (!current()) return
      if (!poll.ok) throw Error(job.answer)
      const suffix = job.bridge_job_id ? ' · IATP ' + job.bridge_job_id.slice(0,8) : ''
      status.textContent = job.stage + suffix
      if (job.status !== 'running') {
        if (!job.result) throw Error('空间任务执行失败，请检查本机 GIS 和 MCP 服务。')
        showSpatialResult(job.result)
        return
      }
      await new Promise(resolve => setTimeout(resolve, 1800))
    }
  } catch (error) {
    if (current()) {
      message(error.message || '无法连接空间规划服务。')
      status.textContent = '空间任务未完成'
    }
  } finally {
    if (current()) {
      spatialBusy = false
      renderControls()
    }
  }
}

form.onsubmit = async event => {
  event.preventDefault()
  const text = input.value.trim()
  if (scene === 'custom' && text) {
    input.value = ''
    return runSpatial(text)
  }
  if (busy || !text || scene !== 'demo') return
  message(text, 'user')
  input.value = ''
  clearResults()
  busy = true
  renderControls()
  status.textContent = '正在处理本轮请求…'
  try {
    const response = await fetch('/chat', {
      method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify({text, slots}),
    })
    const data = await response.json()
    if (response.ok) {
      slots = data.slots
      message(data.rows?.length ? data.answer.split('\n').slice(0, data.result.recommended ? 3 : 2).join('\n') : data.answer)
      if (data.explanation) message('模型解读 · ' + data.explanation, 'explanation')
      if (data.notice) message(data.notice)
      showResult(data)
    } else {
      message(data.answer)
    }
    status.textContent = response.ok ? '本轮已完成' : '本轮失败，可重试'
  } catch {
    message('无法读取服务响应，请检查本地服务后重试。')
    status.textContent = '连接失败'
  } finally {
    busy = false
    renderControls()
    input.focus()
  }
}
changeScene('demo')
tripMap.start()
