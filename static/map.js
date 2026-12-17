const CITY_CENTER = [118.781, 32.045]
const BASEMAP_ATTRIBUTION = '<a href="https://www.openstreetmap.org/copyright">© OpenStreetMap contributors</a>'
export const MODES = {foot:'步行', bike:'骑行', bus:'公交', subway:'地铁', drive:'驾车'}
const COLORS = {foot:'#007455', bike:'#157a91', bus:'#194fbe', subway:'#793abc', drive:'#a5481b'}
const collection = (features = []) => ({type:'FeatureCollection', features})
const feature = (type, coordinates, properties = {}) => ({type:'Feature', properties, geometry:{type, coordinates}})

async function readData(file) {
  const response = await fetch('/map-data/' + file)
  if (!response.ok) throw new Error('地图资源缺失')
  return response.json()
}

async function getBaseStyle() {
  const names = ['water', 'landcover', 'roads']
  try {
    const layers = await Promise.all(names.map(name => readData(name + '.geojson')))
    return {
      label:'南京中心城区 · 本地 OSM 底图',
      style:{
        version:8,
        sources:Object.fromEntries(names.map((name, index) => [
          name, {type:'geojson', data:layers[index], attribution:BASEMAP_ATTRIBUTION},
        ])),
        layers:[
          {id:'base', type:'background', paint:{'background-color':'#eff0e8'}},
          {id:'parks', type:'fill', source:'landcover', filter:['==',['geometry-type'],'Polygon'], paint:{'fill-color':'#cbe0c3'}},
          {id:'water-fill', type:'fill', source:'water', filter:['==',['geometry-type'],'Polygon'], paint:{'fill-color':'#a9d7e1'}},
          {id:'water-line', type:'line', source:'water', filter:['==',['geometry-type'],'LineString'], paint:{'line-color':'#a9d7e1','line-width':3}},
          {id:'road-outline', type:'line', source:'roads', paint:{'line-color':'#cecec2','line-width':['interpolate',['linear'],['zoom'],12,1,16,6]}},
          {id:'road-fill', type:'line', source:'roads', paint:{'line-color':'#fff','line-width':['interpolate',['linear'],['zoom'],12,0.5,16,4.5]}},
        ],
      },
    }
  } catch {
    return {label:'OpenFreeMap 在线底图', style:'https://tiles.openfreemap.org/styles/positron'}
  }
}

function addOverlays(map) {
  for (const id of ['activity-area', 'itinerary', 'activity-pois', 'recommended-stop']) {
    map.addSource(id, {type:'geojson', data:collection()})
  }
  map.addLayer({id:'area-fill', type:'fill', source:'activity-area', paint:{'fill-color':'#42a982','fill-opacity':0.26}})
  map.addLayer({id:'area-border', type:'line', source:'activity-area', paint:{'line-color':'#176a53','line-width':2,'line-dasharray':[2,2]}})
  const layout = {'line-cap':'round','line-join':'round'}
  map.addLayer({id:'itinerary-outline', type:'line', source:'itinerary', layout, paint:{'line-width':8,'line-color':'#fff'}})
  map.addLayer({id:'itinerary-line', type:'line', source:'itinerary', layout, paint:{'line-width':4.5,'line-color':['get','color']}})
  map.addLayer({id:'poi-dots', type:'circle', source:'activity-pois', paint:{
    'circle-radius':['interpolate',['linear'],['zoom'],12,3,16,6],
    'circle-color':'#ba5e25','circle-stroke-color':'#fff','circle-stroke-width':1,
  }})
  map.addLayer({id:'recommended-dot', type:'circle', source:'recommended-stop', paint:{
    'circle-radius':9,'circle-color':'#17604e','circle-stroke-color':'#fff','circle-stroke-width':3,
  }})
}

export function createTripMap({container, caption, sourceLabel, onPick, onAssets}) {
  let map, ready = false, routes = {}, space = null, markers = [], popup = null
  let view = {scene:'demo', mode:'bus', stops:{}, picking:null}
  const routeModes = () => Object.keys(MODES).filter(mode => routes[mode]?.legs?.length)
  const firstDemo = () => routes[routeModes()[0]]
  const demoStops = () => {
    const stops = firstDemo()?.stops || []
    return {origin:stops[0]?.coordinate || null, destination:stops[1]?.coordinate || null}
  }
  function stopsForView() {
    if (view.scene === 'space' && space) {
      return {origin:space.parameters.origin.coordinate, destination:space.parameters.destination.coordinate}
    }
    return view.scene === 'custom' ? view.stops : demoStops()
  }
  function fit(positions) {
    if (!positions.length) return map.jumpTo({center:CITY_CENTER, zoom:13.4})
    if (positions.length === 1) return map.easeTo({center:positions[0], zoom:Math.max(map.getZoom(), 14)})
    const bounds = new maplibregl.LngLatBounds()
    positions.forEach(position => bounds.extend(position))
    map.fitBounds(bounds, {padding:56, maxZoom:15.5, duration:280})
  }
  function render(shouldFit) {
    container.dataset.picking = String(Boolean(view.picking))
    const route = view.scene === 'demo' ? routes[view.mode] : null
    const sample = view.scene === 'space' ? space : view.analysis?.space
    const recommended = view.analysis?.recommendation
    const verifiedRoute = recommended?.route || view.analysis?.route
    const routesToDraw = route ? route.legs.map(leg => leg.coordinates) : (verifiedRoute?.routes || sample?.routes || [])
    const lines = routesToDraw.filter(line => line?.length >= 2)
    const areas = sample?.areas || []
    const selectedTypes = sample?.parameters.selectedTypes || []
    const pois = (sample?.pois || []).filter(poi => !selectedTypes.length || selectedTypes.includes(poi.type))
    if (view.scene === 'custom') {
      if (view.picking) caption.textContent = '请点击地图设置所选地点。'
      else if (verifiedRoute) caption.textContent = 'IATP 路线 · ' + verifiedRoute.sources.join(' / ') +
        (verifiedRoute.fallback ? ' · 有路线回退' : '') + (view.analysis.cached ? ' · 空间命中缓存' : '')
      else if (sample) caption.textContent = (view.analysis.cached ? 'IATP 活动空间 · 命中计算缓存' : 'IATP 实际活动空间') +
        ' · ' + pois.length + ' 个所选类别候选' +
        (sample.gap?.walk_fallback || sample.source?.routeSource === 'straight_line' ? ' · 基线路线有回退' : '')
      else caption.textContent = '自定义坐标 · 填写条件或通过对话计算。'
    } else if (sample) {
      caption.textContent = '预计算活动空间样例 · ' + pois.length + ' 个所选类别设施点，可点击查看。'
    } else if (route) {
      caption.textContent = '固定通勤预计算 · ' + MODES[view.mode] + ' · 家 → 单位 → 家'
    } else {
      caption.textContent = routeModes().length ? '本轮暂无可对应的固定通勤路线。' :
        '当前 Demo 提供自建指标。配置 IATP_MAP_DATA_DIR 后可加载本机路线和活动空间样例。'
    }
    if (!ready) return
    popup?.remove()
    map.getSource('itinerary').setData(collection(lines.map(coordinates => feature(
      'LineString', coordinates, {color:COLORS[view.mode] || COLORS.bus},
    ))))
    map.getSource('activity-area').setData(collection(areas.map(geometry => ({type:'Feature', properties:{}, geometry}))))
    map.getSource('activity-pois').setData(collection(pois.map(poi => feature('Point', poi.coordinate, {
      name:poi.name, type:sample.categories.find(category => category.id === poi.type)?.label || poi.type,
      contribution:poi.contribution ?? '', distance:poi.distance ?? '',
    }))))
    map.getSource('recommended-stop').setData(collection(recommended ? [
      feature('Point', recommended.point.coordinate, {name:recommended.point.name, type:'已复核推荐'}),
    ] : []))
    markers.forEach(marker => marker.remove())
    const positions = Object.entries(stopsForView()).filter(([,coordinate]) => coordinate)
    markers = positions.map(([key, coordinate]) => {
      const marker = document.createElement('span')
      marker.className = 'map-pin ' + key
      marker.textContent = key === 'origin' ? 'A' : 'B'
      marker.setAttribute('aria-label', key === 'origin' ? '地图出发地标记' : '地图目的地标记')
      marker.setAttribute('role','img')
      return new maplibregl.Marker({element:marker}).setLngLat(coordinate).addTo(map)
    })
    if (shouldFit) {
      const boundaries = areas.flatMap(area => area.type === 'Polygon' ? area.coordinates.flat() : area.coordinates.flat(2))
      fit([...positions.map(([,coordinate]) => coordinate), ...lines.flat(), ...boundaries])
    }
  }
  function showPoi(event) {
    if (view.scene !== 'space' && !view.analysis) return
    const item = event.features[0]
    const content = document.createElement('div')
    const title = document.createElement('strong')
    title.textContent = item.properties.name
    content.append(title)
    for (const [label, value, unit] of [
      ['类型', item.properties.type, ''], ['偏离路线', item.properties.distance, ' 米'],
      ['得分贡献', item.properties.contribution, ''],
    ]) {
      if (value === '' || value == null) continue
      const line = document.createElement('p')
      line.textContent = label + ' · ' + value + unit
      content.append(line)
    }
    popup?.remove()
    popup = new maplibregl.Popup({maxWidth:'260px'}).setLngLat(item.geometry.coordinates).setDOMContent(content).addTo(map)
  }
  async function start() {
    const data = Promise.allSettled([readData('precomputed-chains.json'), readData('activity-space-demo.json')])
    const base = await getBaseStyle()
    try {
      map = new maplibregl.Map({container, style:base.style, center:CITY_CENTER, zoom:13.4})
      map.addControl(new maplibregl.NavigationControl({showCompass:false}), 'top-right')
      map.on('error', () => {
        sourceLabel.textContent = ready ? base.label + ' · 部分资源未能加载' : '底图加载失败，请检查地图服务或本机资源。'
      })
      map.once('load', () => {
        addOverlays(map)
        ready = true
        sourceLabel.textContent = base.label
        map.on('click', 'poi-dots', showPoi)
        map.on('click', 'recommended-dot', showPoi)
        map.on('click', event => {
          if (view.picking) onPick(view.picking, [event.lngLat.lng, event.lngLat.lat])
        })
        render(true)
      })
    } catch {
      sourceLabel.textContent = '地图无法启动，请检查浏览器的 WebGL 支持。'
    }
    const [routeData, spaceData] = await data
    routes = routeData.value?.modes || {}
    space = spaceData.value?.success && spaceData.value.areas?.length ? spaceData.value : null
    onAssets({modes:routeModes(), demoStops:demoStops(), spaceStops:space ? {
      origin:space.parameters.origin.coordinate, destination:space.parameters.destination.coordinate,
    } : null})
    render(true)
  }
  return {start, setView(next, shouldFit = true) { view = next; render(shouldFit) }}
}
