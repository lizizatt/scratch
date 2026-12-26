import './style.css';
import L from 'leaflet';
import * as THREE from 'three';
import { OrbitControls } from 'three/addons/controls/OrbitControls.js';
import { STLLoader } from 'three/addons/loaders/STLLoader.js';

const $ = (id) => document.getElementById(id);
const places = {
  oakland: { lat: 37.8052, lon: -122.2726, name: 'Oakland City Hall' },
  berkeley: { lat: 37.8719, lon: -122.2585, name: 'UC Berkeley' },
  tamalpais: { lat: 37.9235, lon: -122.5965, name: 'Mount Tamalpais' },
  griffith: { lat: 34.1184, lon: -118.3004, name: 'Griffith Observatory' },
};
let selected = { ...places.oakland };
let footprint = squarePositions();
let selectionVersion = 0;
let working = false;
let activeModel = null;
let renderer, camera, scene, controls, mesh;
let cameraDistance = 200;
const cameraTarget = new THREE.Vector3();

const map = L.map('map', { scrollWheelZoom: false }).setView([selected.lat, selected.lon], 16);
L.tileLayer('https://tile.openstreetmap.org/{z}/{x}/{y}.png', {
  maxZoom: 19, attribution: '&copy; <a href="https://www.openstreetmap.org/copyright">OpenStreetMap</a>',
}).addTo(map);
const pin = L.marker([selected.lat, selected.lon], {
  draggable: true,
  icon: L.divIcon({ html: '<div class="map-pin"></div>', className: '', iconSize: [24, 30], iconAnchor: [12, 27] }),
}).addTo(map);
const boundary = L.polygon(footprint, { color: '#f4c95d', weight: 1.5, fillOpacity: 0.08, interactive: false }).addTo(map);
const corners = [];
let draggedCorner = null;
function metersPerDegree(lat) {
  const phi = lat * Math.PI / 180;
  const w = Math.sqrt(1 - 0.00669437999014 * Math.sin(phi) ** 2);
  return { lat: Math.PI / 180 * 6378137 * (1 - 0.00669437999014) / w ** 3,
    lon: Math.PI / 180 * 6378137 * Math.cos(phi) / w };
}
function squarePositions() {
  const scale = metersPerDegree(selected.lat);
  const dy = Number($('radius').value) / scale.lat;
  const dx = Number($('radius').value) / scale.lon;
  return [[selected.lat - dy, selected.lon - dx], [selected.lat - dy, selected.lon + dx], [selected.lat + dy, selected.lon + dx], [selected.lat + dy, selected.lon - dx]];
}
function footprintSize() {
  const bounds = L.latLngBounds(footprint), scale = metersPerDegree(selected.lat);
  return [(bounds.getEast() - bounds.getWest()) * scale.lon, (bounds.getNorth() - bounds.getSouth()) * scale.lat];
}
function syncBoundary() {
  boundary.setLatLngs(footprint);
  corners.forEach((corner, index) => { if (corner !== draggedCorner) corner.setLatLng(footprint[index]); });
}
function fitBoundary() { map.fitBounds(boundary.getBounds(), { padding: [24, 24], maxZoom: 17 }); }
function changed() {
  selectionVersion += 1;
  if (activeModel) {
    $('model-title').textContent = 'Settings changed. Preview and download show the previous model.';
  }
}
function choose(place, pan = true) {
  const before = metersPerDegree(selected.lat), after = metersPerDegree(place.lat);
  footprint = footprint.map(([lat, lon]) => [place.lat + (lat - selected.lat) * before.lat / after.lat, place.lon + (lon - selected.lon) * before.lon / after.lon]);
  selected = { ...place };
  pin.setLatLng([place.lat, place.lon]);
  syncBoundary();
  if (pan) fitBoundary();
  $('place-name').textContent = place.name;
  $('coordinates').textContent = `${place.lat.toFixed(4)}, ${place.lon.toFixed(4)}`;
  changed();
}
const cornerNames = ['southwest', 'southeast', 'northeast', 'northwest'];
cornerNames.forEach((name, index) => {
  const corner = L.marker(footprint[index], {
    draggable: true,
    title: `Move ${name} corner`, alt: `Move ${name} corner`,
    icon: L.divIcon({ className: 'resize-corner', iconSize: [28, 28], iconAnchor: [14, 14] }),
  }).addTo(map);
  corner.on('dragstart', () => { draggedCorner = corner; });
  corner.on('drag', () => {
    // Leaflet preserves the initial grab offset; don't reposition its active handle.
    const point = corner.getLatLng();
    footprint[index] = [point.lat, point.lng];
    const center = L.latLngBounds(footprint).getCenter();
    selected = { lat: center.lat, lon: center.lng, name: 'Selected map location' };
    pin.setLatLng(center);
    $('place-name').textContent = selected.name;
    $('coordinates').textContent = `${center.lat.toFixed(4)}, ${center.lng.toFixed(4)}`;
    $('radius').value = Math.max(...footprintSize()) / 2;
    updateSettings();
    changed();
  });
  corner.on('dragend', () => { draggedCorner = null; syncBoundary(); fitBoundary(); });
  corners.push(corner);
});
map.on('click', ({ latlng }) => choose({ lat: latlng.lat, lon: latlng.lng, name: 'Selected map location' }, false));
pin.on('drag', () => {
  const p = pin.getLatLng();
  choose({ lat: p.lat, lon: p.lng, name: 'Selected map location' }, false);
});
document.querySelectorAll('[data-place]').forEach((button) => button.addEventListener('click', () => {
  const place = places[button.dataset.place];
  choose(place);
  $('address').value = place.name;
  $('search-results').replaceChildren();
}));

async function api(url, options) {
  const response = await fetch(url, options);
  const data = await response.json();
  if (!response.ok) throw new Error(data.error || 'The service could not complete this request.');
  return data;
}
$('search-form').addEventListener('submit', async (event) => {
  event.preventDefault();
  const container = $('search-results');
  container.textContent = '';
  $('search-button').disabled = true;
  try {
    const { results } = await api(`/api/search?q=${encodeURIComponent($('address').value)}`);
    if (!results.length) { const p = document.createElement('p'); p.textContent = 'No places found. Try a city and state, or click the map.'; container.append(p); }
    results.forEach((place) => {
      const button = document.createElement('button');
      button.type = 'button';
      button.textContent = place.name;
      button.addEventListener('click', () => { choose(place); $('address').value = place.name.split(',').slice(0, 2).join(','); container.replaceChildren(); });
      container.append(button);
    });
  } catch (error) { const p = document.createElement('p'); p.textContent = error.message; container.append(p); }
  finally { $('search-button').disabled = false; }
});
function updateSettings() {
  const dimensions = footprintSize(), span = Math.max(...dimensions);
  $('area-value').textContent = `${dimensions.map(Math.round).join(' × ')} m`;
  const detail = $('resolution');
  // API tolerance covers projection differences, not extra selectable map area.
  // Reserve it here; only ignore floating-point noise at exact size boundaries.
  [...detail.options].forEach((option) => { option.disabled = span > Number(option.value) * 400 + 1e-6; });
  if (span > Number(detail.value) * 400 + 1e-6) {
    const valid = [...detail.options].find((option) => !option.disabled);
    if (valid) detail.value = valid.value;
  }
  syncBoundary();
}
window.addEventListener('pageshow', () => {
  // History can restore native form values after this module created its shape.
  // Keep geometry as the source of truth rather than showing a different size.
  $('radius').value = Math.max(...footprintSize()) / 2;
  updateSettings();
});
$('radius').addEventListener('input', () => {
  const factor = Number($('radius').value) * 2 / Math.max(...footprintSize());
  if (!Number.isFinite(factor)) return;
  footprint = footprint.map(([lat, lon]) => [selected.lat + (lat - selected.lat) * factor, selected.lon + (lon - selected.lon) * factor]);
  updateSettings(); changed();
});
['resolution', 'size', 'vegetation'].forEach((id) => $(id).addEventListener('input', changed));
$('radius').addEventListener('change', fitBoundary);

function initViewer() {
  const element = $('viewer');
  try { renderer = new THREE.WebGLRenderer({ antialias: true, alpha: true }); }
  catch { element.textContent = '3D preview needs WebGL. You can still generate and download your STL.'; element.style.padding = '90px 30px'; return; }
  renderer.setPixelRatio(Math.min(window.devicePixelRatio, 2));
  renderer.setClearColor(0x0b0b0b, 1);
  renderer.outputColorSpace = THREE.SRGBColorSpace;
  element.append(renderer.domElement);
  scene = new THREE.Scene();
  camera = new THREE.PerspectiveCamera(35, 1, 0.1, 5000);
  controls = new OrbitControls(camera, renderer.domElement);
  controls.enableDamping = true;
  controls.maxPolarAngle = Math.PI * 0.49;
  controls.minDistance = 30; controls.maxDistance = 1000;
  scene.add(new THREE.HemisphereLight(0xffffff, 0x555555, 2.6));
  const light = new THREE.DirectionalLight(0xffffff, 3.2); light.position.set(-100, 180, 80); scene.add(light);
  const resize = () => {
    const { width, height } = element.getBoundingClientRect();
    camera.aspect = width / height; camera.updateProjectionMatrix(); renderer.setSize(width, height);
  };
  new ResizeObserver(resize).observe(element); resize();
  renderer.setAnimationLoop(() => { controls.update(); renderer.render(scene, camera); });
  showGeometry(sampleGeometry());
}
function sampleGeometry() {
  // Deliberately illustrative, never downloadable or represented as lidar.
  const count = 90, verts = [], heights = [];
  for (let y = 0; y <= count; y++) {
    heights[y] = [];
    for (let x = 0; x <= count; x++) {
      const a = x / count, b = y / count;
      const mountain = 26 * Math.exp(-((a - .56) ** 2 * 13 + (b - .55) ** 2 * 9));
      const ridges = Math.sin(a * 24 + b * 11) * Math.cos(b * 17 - a * 9) * 2.4 + Math.sin(a * 46 + b * 31) * .7;
      heights[y][x] = 4 + Math.max(0, mountain + ridges * Math.sin(a * Math.PI) * Math.sin(b * Math.PI));
    }
  }
  const vertex = (x, y, bottom = false) => [x / count * 120, y / count * 120, bottom ? 0 : heights[y][x]];
  const tri = (a,b,c) => verts.push(...a,...b,...c);
  for (let y = 0; y < count; y++) for (let x = 0; x < count; x++) {
    tri(vertex(x,y),vertex(x+1,y),vertex(x+1,y+1)); tri(vertex(x,y),vertex(x+1,y+1),vertex(x,y+1));
  }
  const edges = [Array.from({length:count+1},(_,x)=>[x,0]),Array.from({length:count+1},(_,y)=>[count,y]),Array.from({length:count+1},(_,x)=>[count-x,count]),Array.from({length:count+1},(_,y)=>[0,count-y])];
  for (const edge of edges) for(let i=0;i<count;i++) {
    const [x,y]=edge[i], [u,v]=edge[i+1];
    tri(vertex(x,y),vertex(x,y,true),vertex(u,v,true));tri(vertex(x,y),vertex(u,v,true),vertex(u,v));
    tri([60,60,0],vertex(u,v,true),vertex(x,y,true));
  }
  const geometry = new THREE.BufferGeometry(); geometry.setAttribute('position',new THREE.Float32BufferAttribute(verts,3)); geometry.computeVertexNormals(); return geometry;
}
function showGeometry(geometry) {
  if (!renderer) { geometry.dispose(); return; }
  if (mesh) { scene.remove(mesh); mesh.geometry.dispose(); mesh.material.dispose(); }
  geometry.computeBoundingBox();
  const box = geometry.boundingBox;
  const size = box.getSize(new THREE.Vector3());
  const colors = [], point = geometry.getAttribute('position');
  const low = new THREE.Color(0x777777), high = new THREE.Color(0xeeeeee);
  for (let i=0;i<point.count;i++) { const color = low.clone().lerp(high,Math.max(0,Math.min(1,(point.getZ(i)-box.min.z)/Math.max(size.z,1)))); colors.push(color.r,color.g,color.b); }
  geometry.setAttribute('color',new THREE.Float32BufferAttribute(colors,3));
  geometry.center(); geometry.rotateX(-Math.PI/2);
  mesh = new THREE.Mesh(geometry,new THREE.MeshStandardMaterial({ vertexColors:true, roughness:.92, metalness:0, flatShading:true, wireframe:$('wireframe').getAttribute('aria-pressed')==='true' }));
  mesh.position.y = size.z / 2 - 20;
  scene.add(mesh);
  cameraTarget.copy(mesh.position);
  cameraDistance = Math.max(size.x,size.y,size.z) * 1.95;
  resetCamera();
}
function resetCamera() { if(!renderer)return; controls.target.copy(cameraTarget); const distance=cameraDistance * Math.max(1, 1/camera.aspect); controls.maxDistance=Math.max(1000,distance*10); camera.far=Math.max(5000,distance*20); camera.updateProjectionMatrix(); camera.position.set(distance*.7,distance*.68,distance*.8).add(cameraTarget); controls.update(); }
$('reset-view').addEventListener('click',resetCamera);
$('wireframe').addEventListener('click',() => { const on=$('wireframe').getAttribute('aria-pressed')!=='true'; $('wireframe').setAttribute('aria-pressed',String(on)); if(mesh)mesh.material.wireframe=on; });
initViewer();

$('generate').addEventListener('click', async () => {
  if (working) return;
  const dimensions = footprintSize();
  const options = { lat: selected.lat, lon: selected.lon, footprint: footprint.map(([lat, lon]) => [lon, lat]), res:Number($('resolution').value), size:Number($('size').value), vegetation:$('vegetation').checked };
  $('error').hidden = true;
  if (Math.max(...dimensions) > 4000 + 1e-6) { $('error').textContent='Keep the footprint within 4 km across.'; $('error').hidden=false; return; }
  if (Math.max(...dimensions) > 400 * options.res + 1e-6) { $('error').textContent='Choose coarser detail or a smaller area.'; $('error').hidden=false; return; }
  working=true; $('generate').disabled=true; $('generate').textContent='Generating…'; $('progress').hidden=false; $('progress-text').textContent='Connecting to lidar…';
  const version = selectionVersion;
  const name = selected.name;
  try {
    const {id} = await api('/api/models',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(options)});
    let result;
    for (let attempt=0;attempt<600;attempt++) {
      result = await api(`/api/models/${id}`);
      $('progress-text').textContent=result.message;
      if(result.status==='error')throw new Error(result.message);
      if(result.status==='ready')break;
      await new Promise(resolve=>setTimeout(resolve,2000));
    }
    if(result.status!=='ready')throw new Error('This model is taking longer than expected. Please try again with a smaller area.');
    const url=`/api/models/${id}/model.stl`;
    const response=await fetch(url);
    if(!response.ok)throw new Error('Could not load the generated STL. Try generating it again.');
    const stl=await response.blob();
    const geometry=new STLLoader().parse(await stl.arrayBuffer());
    showGeometry(geometry);
    activeModel=result;
    const flat = result.points === 0;
    const partial = !flat && (result.filled_fraction >= 0.01 || result.failed_tiles > 0);
    $('preview-kind').textContent=flat ? 'No lidar · flat base' : partial ? 'Partial lidar · gaps estimated' : `${result.provider || 'USGS'} lidar`;
    $('model-title').textContent=selectionVersion===version ? name : 'Settings changed. Preview and download show the previous model.';
    $('model-description').hidden=false;
    $('model-description').textContent=flat ? 'No usable lidar returns. Flat base only.' : `${dimensions.map(Math.round).join(' × ')} m · ${result.points.toLocaleString()} points · ${options.res} m detail${partial ? ' · Missing areas estimated from nearby returns.' : ''}`;
    $('metric-size').textContent=`${Number(result.width_mm.toFixed(1))} × ${Number((result.depth_mm ?? result.width_mm).toFixed(1))} mm`;
    $('metric-height').textContent=`${result.height_mm.toFixed(1)} mm`;
    $('metric-triangles').textContent=result.triangles.toLocaleString();
    // Save the exact preview bytes locally: a second server navigation can lose
    // hosted authentication or fail after the server expires this model.
    const download=$('download'), previousDownload=download.href;
    download.href=URL.createObjectURL(stl);
    download.classList.remove('disabled'); download.setAttribute('aria-disabled','false'); download.removeAttribute('tabindex');
    download.setAttribute('download',`terrain-${result.lat.toFixed(4)}-${result.lon.toFixed(4)}.stl`);
    if(previousDownload?.startsWith('blob:'))URL.revokeObjectURL(previousDownload);
    $('source').hidden=false;
    if (result.project) {
      const sourceLink=document.createElement('a'); sourceLink.href=`${result.project}/ept.json`; sourceLink.textContent=result.source_label || 'USGS 3DEP source'; sourceLink.target='_blank'; sourceLink.rel='noopener'; $('source').replaceChildren(sourceLink,document.createTextNode(` · 2 mm base${result.outlier_points ? ` · ${result.outlier_points.toLocaleString()} isolated returns removed` : ''}`));
    } else { $('source').textContent='2 mm base · No measured terrain'; }
  } catch(error) { $('error').textContent=error.message; $('error').hidden=false; }
  finally { working=false; $('generate').disabled=false; $('generate').textContent='Generate'; $('progress').hidden=true; }
});
