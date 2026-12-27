/* Art Workstation viewer.
 *
 * Three.js is vendored under /static/vendor (no CDN, no network at runtime);
 * everything else - routing, auth, notes, collision - is the stdlib server.
 */
import * as THREE from "three";
import { OrbitControls } from "three/addons/controls/OrbitControls.js";
import { GLTFLoader } from "three/addons/loaders/GLTFLoader.js";
import { OBJLoader } from "three/addons/loaders/OBJLoader.js";
import { MTLLoader } from "three/addons/loaders/MTLLoader.js";
import { ConvexGeometry } from "three/addons/geometries/ConvexGeometry.js";

const $ = (id) => document.getElementById(id);

const state = {
  fullDetail: new Set(), // asset ids whose full model was asked for over the light copy
  showingLight: false,
  assets: [],
  asset: null,          // the full /api/assets/<id> payload
  level: "source",
  geometryMode: false,
  wireframe: false,
  collision: true,
  token: localStorage.getItem("aw_token") || "",
  sceneObjects: { model: null, collision: null, ghost: null },
  textureMode: "image",      // the texture previewer's view: image, tiled, channels, sphere
  sphereRepeat: 1,
  sphereUrls: [],            // blob: URLs of the maps on the sphere, revoked when it goes
  compare: null,        // null | "overlay" | "side": the previous version on screen
  viewMode: "textured", // textured | geometry | uv | texel (W4)
  normals: false,       // normals drawn as short lines
  scale: false,         // the 1.8 m figure, a metre grid and the size in metres
  heatGeometries: new Map(), // mesh -> its per-face texel-density geometry
  texel: null,          // {median, assumed} of the last heat map
  me: null,             // /api/me: accounts on? who is signed in, and what they can do
  originals: new Map(), // material -> {color, map, ...} for the exposure sliders
  meshMaterials: new Map(), // mesh -> the material(s) it was loaded with
  selectSeq: 0,         // the newest selectAsset call wins; older ones stop
  lodJob: null,         // id of the LOD job this tab is waiting on
  pinning: false,       // "Pin to model" pressed: the next click on the model places it
  pinDraft: null,       // {point, normal} waiting for the note text
  activeNote: null,     // the note whose view is on screen
  flight: null,         // camera animation towards a note's view
  maxUpload: 0,         // /api/health max_upload_bytes: bigger files are refused here, unsent
};

/* "86 MB", "1.5 MB": the same wording the server uses. */
function megabytes(size) {
  if (size < 1024 * 1024) return `${Math.max(1, Math.round(size / 1024)).toLocaleString()} KB`;
  const value = size / (1024 * 1024);
  return value < 10 ? `${value.toFixed(1)} MB` : `${Math.round(value).toLocaleString()} MB`;
}

/* Refuse an over-limit file before sending it: a 600 MB upload should not
 * travel the whole way only to be turned down (9 Nov 2026 test). */
function checkUploadSize(file) {
  if (state.maxUpload && file.size > state.maxUpload) {
    const needed = Math.ceil(file.size / (1024 * 1024)) + 1;
    throw new Error(`${file.name} is ${megabytes(file.size)}; the Art Workstation takes files `
      + `up to ${megabytes(state.maxUpload)}. Upload a lighter copy (decimate it first), `
      + `or raise the limit with --max-upload-mb ${needed} (for example: "Start AssetGatekeeper.bat" --max-upload-mb ${needed})`);
  }
}

/* "rock.obj: why" - without naming the file twice when the reason already does. */
function refusal(file, error) {
  const message = String(error && error.message || error);
  return message.startsWith(file.name) ? message : `${file.name}: ${message}`;
}

/* The header status line. A refusal is shown in red so it is not missed. */
function setStatus(text, bad = false) {
  const element = $("status");
  element.textContent = text;
  element.classList.toggle("status-bad", Boolean(bad));
}

// Formats the browser can draw. Everything else the server stores is measured
// (or labelled unverified) but gets the "no 3D preview" panel instead of being
// fed to the glTF loader, which used to fail with "not valid JSON" and leave
// the previous asset on screen.
const PREVIEW_SUFFIXES = [".glb", ".gltf", ".obj"];
const suffixOf = (name) => {
  const lower = String(name || "").toLowerCase();
  return lower.includes(".") ? lower.slice(lower.lastIndexOf(".")) : "";
};
const previewType = (asset) => (asset && asset.preview && asset.preview.type) || "";
// FBX (and anything else the server converts) arrives as preview.glb.
const previewable = (asset) => !!asset && (previewType(asset) === "glb"
  || (asset.kind === "mesh" && PREVIEW_SUFFIXES.includes(suffixOf(asset.filename))));
const converted = (asset) => previewType(asset) === "glb" && !!(asset.preview && asset.preview.converted);

/* - auth */

async function api(path, options = {}) {
  const headers = Object.assign({}, options.headers || {});
  if (state.token) headers["Authorization"] = `Bearer ${state.token}`;
  const response = await fetch(path, Object.assign({}, options, { headers }));

  if (response.status === 401 && state.me && state.me.accounts) {
    showSignIn("Sign in to continue.");
    throw new Error("sign in to continue");
  }
  if (response.status === 401) {
    const supplied = window.prompt("This workstation needs an access token:");
    if (supplied) {
      state.token = supplied.trim();
      localStorage.setItem("aw_token", state.token);
      return api(path, options);           // retry once, with the new token
    }
    throw new Error("unauthorised");
  }
  if (!response.ok) {
    let detail = response.statusText;
    let body = null;
    try { body = await response.json(); detail = body.error || detail; } catch (_) { /* not JSON */ }
    const error = new Error(detail);
    error.status = response.status;
    error.body = body;
    throw error;
  }
  return response;
}

const json = (path, options) => api(path, options).then((r) => r.json());

/* - three.js */

const host = $("canvas-host");
const scene = new THREE.Scene();
scene.background = new THREE.Color(0x0d1016);

const camera = new THREE.PerspectiveCamera(45, 1, 0.01, 5000);
camera.position.set(2.4, 1.8, 3.2);

const renderer = new THREE.WebGLRenderer({ antialias: true, alpha: false });
renderer.setPixelRatio(Math.min(window.devicePixelRatio, 2));
renderer.toneMapping = THREE.ACESFilmicToneMapping;
renderer.toneMappingExposure = 1.0;
host.appendChild(renderer.domElement);

const controls = new OrbitControls(camera, renderer.domElement);
controls.enableDamping = true;
controls.dampingFactor = 0.08;

scene.add(new THREE.HemisphereLight(0xbcd0ff, 0x22262e, 1.6));
const key = new THREE.DirectionalLight(0xffffff, 2.4);
key.position.set(4, 8, 6);
scene.add(key);
const rim = new THREE.DirectionalLight(0x7aa2f7, 1.2);
rim.position.set(-6, 2, -4);
scene.add(rim);

const grid = new THREE.GridHelper(20, 40, 0x2a3444, 0x1a212c);
grid.material.opacity = 0.55;
grid.material.transparent = true;
scene.add(grid);

function resize() {
  const width = host.clientWidth || 1;
  const height = host.clientHeight || 1;
  renderer.setSize(width, height, false);
  camera.aspect = width / height;
  camera.updateProjectionMatrix();
}
window.addEventListener("resize", resize);
new ResizeObserver(resize).observe(host);

function animate() {
  requestAnimationFrame(animate);
  stepFlight();
  controls.update();
  renderer.render(scene, camera);
  placePins();
}

/* - loading */

// A .gltf's .bin and textures, and an .obj's .mtl and maps, are fetched by
// the loaders themselves; in token mode they need the token on the URL.
const manager = new THREE.LoadingManager();
manager.setURLModifier((url) => {
  if (!state.token || url.startsWith("data:") || url.startsWith("blob:")) return url;
  return url + (url.includes("?") ? "&" : "?") + `token=${encodeURIComponent(state.token)}`;
});
const gltfLoader = new GLTFLoader(manager);

function disposeObject(object) {
  if (!object) return;
  object.traverse((node) => {
    // In Geometry mode a mesh wears the shared normal material; dispose the
    // material it was loaded with instead (and keep the shared one alive).
    if (state.meshMaterials.has(node)) node.material = state.meshMaterials.get(node);
    if (node.geometry) node.geometry.dispose();
    if (node.material) {
      const materials = Array.isArray(node.material) ? node.material : [node.material];
      materials.forEach((material) => {
        for (const value of Object.values(material)) {
          if (value && value.isTexture) value.dispose();
        }
        if (material !== normalMaterial) material.dispose();
      });
    }
  });
  scene.remove(object);
}

/* The one way to empty the viewport. Called on every selection, on delete and
 * when a load fails, so nothing of the previous asset - model, collision box,
 * material sliders - can be left on screen under another asset's name. */
function clearModel() {
  $("detail-toggle").hidden = true;
  clearGhost();
  clearInspection();
  disposeObject(state.sceneObjects.model);
  state.sceneObjects.model = null;
  disposeObject(state.sceneObjects.collision);
  state.sceneObjects.collision = null;
  state.meshMaterials.clear();
  state.originals.clear();
  $("materials").innerHTML = '<div class="empty">No 3D model loaded.</div>';
  showPreviewWarning("");
  $("full-detail").hidden = true;
  hideTexture();
  setPinning(false);
  state.pinDraft = null;
  $("note-pin").disabled = true;
  renderPins();
}

function showPreviewWarning(text, kind = "converted") {
  const banner = $("preview-warning");
  banner.textContent = text;
  banner.dataset.kind = kind;
  banner.hidden = !text;
}

function hideTexture() {
  const view = $("texture-view");
  view.hidden = true;
  const image = $("texture-img");
  if (image.src && image.src.startsWith("blob:")) URL.revokeObjectURL(image.src);
  image.removeAttribute("src");
  $("texture-tiled").style.backgroundImage = "";
  $("sphere-bar").hidden = true;
  for (const url of state.sphereUrls || []) URL.revokeObjectURL(url);
  state.sphereUrls = [];
}

/* - texture previewer (15 Dec 2026)
 * A texture dropped on its own was shown as a flat picture only. Four views now:
 * Image; Tiled (3 x 3, so a seam or a spot that repeats shows); Channels (red,
 * green, blue and alpha one at a time, named for a packed mask); Sphere (lit, in
 * three.js, with the other maps of the same set found in the library by name:
 * T_Rock_BaseColor + T_Rock_Normal + T_Rock_ORM). Nothing is stored or changed. */

// Map words, longest first so "_BaseColor" wins over "_Color" and "_ORM" over "_M".
const TEXTURE_MAP_WORDS = [
  ["occlusionroughnessmetallic", "orm"], ["metallicsmoothness", "metallicSmoothness"],
  ["ambientocclusion", "ao"], ["metallicroughness", "metallicRoughness"],
  ["displacement", "height"], ["basecolor", "base"], ["base_color", "base"], ["roughness", "roughness"],
  ["normalmap", "normal"], ["metalness", "metallic"], ["occlusion", "ao"], ["emissive", "emissive"],
  ["emission", "emissive"], ["metallic", "metallic"], ["diffuse", "base"], ["opacity", "alpha"],
  ["maskmap", "maskMap"], ["albedo", "base"], ["normal", "normal"], ["height", "height"],
  ["colour", "base"], ["color", "base"], ["rough", "roughness"], ["metal", "metallic"],
  ["alpha", "alpha"], ["diff", "base"], ["disp", "height"], ["aorm", "orm"], ["orm", "orm"],
  ["arm", "orm"], ["rma", "rma"], ["mra", "mra"], ["nrm", "normal"], ["nor", "normal"],
  ["col", "base"], ["bc", "base"], ["ao", "ao"], ["d", "base"], ["n", "normal"], ["r", "roughness"],
  ["m", "metallic"], ["e", "emissive"], ["a", "alpha"], ["o", "ao"], ["h", "height"],
];
// What each channel of a packed map holds.
const PACKED_CHANNELS = {
  orm: ["occlusion", "roughness", "metallic", ""], rma: ["roughness", "metallic", "occlusion", ""],
  mra: ["metallic", "roughness", "occlusion", ""], maskMap: ["metallic", "occlusion", "detail mask", "smoothness"],
  metallicSmoothness: ["metallic", "", "", "smoothness"], metallicRoughness: ["", "roughness", "metallic", ""],
};

/* {kind, set, convention} for a texture's file name: which map it is, the name
 * of its set (T_Rock), and the green a normal map's name claims. */
function textureMap(filename) {
  let stem = String(filename || "").replace(/\.[^.]+$/, "");
  stem = stem.replace(/[_-]\d+k?$/i, "");                 // _4k, _02
  const lower = stem.toLowerCase();
  for (const [word, kind] of TEXTURE_MAP_WORDS) {
    const pattern = new RegExp(`(?:^|[_\\-. ])${word.replace("_", "[_\\-]?")}`
      + (kind === "normal" ? "(?:[_\\-]?(gl|ogl|opengl|dx|directx))?" : "") + "$");
    const found = lower.match(pattern);
    if (!found) continue;
    const tag = (found[1] || "").toLowerCase();
    return { kind, set: lower.slice(0, found.index),
             convention: ["dx", "directx"].includes(tag) ? "directx" : tag ? "opengl" : "" };
  }
  return { kind: "", set: lower, convention: "" };
}

/* The textures in the library that belong to the same set, by kind; the
 * selected one first. */
function textureSet(asset) {
  const mine = textureMap(asset.filename);
  const set = { [mine.kind || "base"]: { asset, convention: mine.convention } };
  if (!mine.set) return set;
  for (const other of state.assets || []) {
    if (other.kind !== "texture" || other.id === asset.id) continue;
    const map = textureMap(other.filename);
    if (map.set !== mine.set || !map.kind || set[map.kind]) continue;
    set[map.kind] = { asset: other, convention: map.convention };
  }
  return set;
}

function setTextureMode(mode) {
  const asset = state.asset;
  if (!asset || asset.kind !== "texture" && previewType(asset) !== "image") return;
  state.textureMode = mode;
  for (const button of document.querySelectorAll("[data-texture-mode]")) {
    button.classList.toggle("active", button.dataset.textureMode === mode);
  }
  const image = $("texture-img");
  $("texture-tiled").hidden = mode !== "tiled";
  $("texture-channels").hidden = mode !== "channels";
  image.hidden = mode !== "image";
  if (mode === "tiled") {
    $("texture-tiled").style.backgroundImage = `url("${image.src}")`;
    $("texture-tiled").style.backgroundSize = "33.333% 33.333%";
  } else if (mode === "channels") {
    drawChannels(image, textureMap(asset.filename).kind);
  } else if (mode === "sphere") {
    showSphere(asset).catch((error) => {
      setStatus(`the sphere could not be shown: ${error.message}`, true);
      setTextureMode("image");
    });
  }
}

/* Red, green, blue and alpha side by side as grey, named for a packed map. */
function drawChannels(image, kind) {
  // Drawn off screen and shown as an image: a <canvas> in the viewport would be
  // taken for the 3D view's own.
  const canvas = document.createElement("canvas");
  if (!image.naturalWidth) return;
  const scale = Math.min(1, 512 / Math.max(image.naturalWidth, image.naturalHeight));
  const width = Math.max(1, Math.round(image.naturalWidth * scale));
  const height = Math.max(1, Math.round(image.naturalHeight * scale));
  const source = document.createElement("canvas");
  source.width = width;
  source.height = height;
  const sourceContext = source.getContext("2d", { willReadFrequently: true });
  sourceContext.drawImage(image, 0, 0, width, height);
  const pixels = sourceContext.getImageData(0, 0, width, height).data;
  // Labels scale with the panels, so they stay readable when the sheet is shrunk to fit.
  const fontSize = Math.max(13, Math.round(width / 18));
  const label = fontSize + 10;
  const gap = 8;
  canvas.width = width * 2 + gap;
  canvas.height = (height + label) * 2 + gap;
  const context = canvas.getContext("2d");
  context.fillStyle = "#0d1016";
  context.fillRect(0, 0, canvas.width, canvas.height);
  const roles = PACKED_CHANNELS[kind] || ["", "", "", ""];
  let opaque = true;
  for (let i = 3; i < pixels.length; i += 4) if (pixels[i] !== 255) { opaque = false; break; }
  ["red", "green", "blue", "alpha"].forEach((name, channel) => {
    const panel = context.createImageData(width, height);
    for (let i = 0; i < pixels.length; i += 4) {
      const value = pixels[i + channel];
      panel.data[i] = panel.data[i + 1] = panel.data[i + 2] = value;
      panel.data[i + 3] = 255;
    }
    const x = (channel % 2) * (width + gap);
    const y = Math.floor(channel / 2) * (height + label + gap);
    context.putImageData(panel, x, y + label);
    context.fillStyle = "#c0c8d8";
    context.font = `${fontSize}px system-ui, sans-serif`;
    const role = channel === 3 && opaque ? "empty (opaque)" : roles[channel];
    context.fillText(`${name}${role ? ` - ${role}` : ""}`, x + 4, y + fontSize + 2);
  });
  $("texture-channels").src = canvas.toDataURL("image/png");
}

/* The selected texture and the rest of its set on a lit sphere. */
async function showSphere(asset) {
  const set = textureSet(asset);
  const loader = new THREE.TextureLoader();
  const load = async (entry, colour) => {
    const blob = await (await api(`/api/assets/${entry.asset.id}/preview`)).blob();
    const url = URL.createObjectURL(blob);
    state.sphereUrls.push(url);
    const texture = await loader.loadAsync(url);
    texture.colorSpace = colour ? THREE.SRGBColorSpace : THREE.NoColorSpace;
    texture.wrapS = texture.wrapT = THREE.RepeatWrapping;
    texture.anisotropy = renderer.capabilities.getMaxAnisotropy();
    return texture;
  };
  const material = new THREE.MeshStandardMaterial({ color: 0xffffff, roughness: 0.55, metalness: 0 });
  const used = [];
  const skipped = [];
  const KIND_WORDS = { base: "base colour", ao: "occlusion", roughness: "roughness", metallic: "metallic",
                       emissive: "emissive", alpha: "opacity" };
  for (const [kind, entry] of Object.entries(set)) {
    const name = entry.asset.filename;
    if (set.orm && ["roughness", "metallic", "ao"].includes(kind)) {
      skipped.push(`${name} (the ORM holds it)`);
      continue;
    }
    if (kind === "base") {
      material.map = await load(entry, true);
    } else if (kind === "normal") {
      material.normalMap = await load(entry, false);
      // three.js reads OpenGL (green up); a DirectX map has its green flipped.
      material.normalScale = new THREE.Vector2(1, entry.convention === "directx" ? -1 : 1);
      used.push(`${name} (normal, ${entry.convention === "directx" ? "DirectX" : "OpenGL"})`);
      continue;
    } else if (kind === "orm") {
      // three.js packs the same way: occlusion red, roughness green, metallic blue.
      const texture = await load(entry, false);
      material.aoMap = material.roughnessMap = material.metalnessMap = texture;
      material.roughness = 1;
      material.metalness = 1;
    } else if (kind === "roughness") {
      material.roughnessMap = await load(entry, false);
      material.roughness = 1;
    } else if (kind === "metallic") {
      material.metalnessMap = await load(entry, false);
      material.metalness = 1;
    } else if (kind === "ao") {
      material.aoMap = await load(entry, false);
    } else if (kind === "emissive") {
      material.emissiveMap = await load(entry, true);
      material.emissive = new THREE.Color(0xffffff);
    } else if (kind === "alpha") {
      material.alphaMap = await load(entry, false);
      material.transparent = true;
    } else {
      skipped.push(`${name} (${kind === "height" ? "height: not drawn" : "packed another way: not drawn"})`);
      continue;
    }
    used.push(`${name} (${kind === "orm" ? "occlusion, roughness, metallic" : KIND_WORDS[kind] || kind})`);
  }
  if (!state.asset || state.asset.id !== asset.id || state.textureMode !== "sphere") {
    material.dispose();
    return;
  }
  const sphere = new THREE.Mesh(new THREE.SphereGeometry(1, 128, 96), material);
  sphere.name = "texture sphere";
  disposeObject(state.sceneObjects.model);
  state.sceneObjects.model = sphere;
  scene.add(sphere);
  setSphereRepeat(state.sphereRepeat || 1);
  frameObject(sphere);
  $("texture-view").hidden = true;
  $("sphere-maps").textContent = `On the sphere: ${used.join(", ")}`
    + (skipped.length ? `. Not shown: ${skipped.join(", ")}` : "")
    + (Object.keys(set).length === 1 ? ". Other maps of the set are used when they are in the library with the same name." : "");
  $("sphere-bar").hidden = false;
}

function setSphereRepeat(count) {
  state.sphereRepeat = count;
  for (const button of document.querySelectorAll("[data-sphere-repeat]")) {
    button.classList.toggle("active", Number(button.dataset.sphereRepeat) === count);
  }
  const sphere = state.sceneObjects.model;
  if (!sphere || sphere.name !== "texture sphere") return;
  const material = sphere.material;
  // A sphere's U goes round twice as far as its V: repeat twice as often across
  // so a square texture keeps its proportions.
  for (const key of ["map", "normalMap", "roughnessMap", "metalnessMap", "aoMap", "emissiveMap", "alphaMap"]) {
    if (material[key]) material[key].repeat.set(count * 2, count);
  }
}

function leaveSphere() {
  const sphere = state.sceneObjects.model;
  if (sphere && sphere.name === "texture sphere") {
    disposeObject(sphere);
    state.sceneObjects.model = null;
  }
  $("sphere-bar").hidden = true;
  $("texture-view").hidden = false;
  setTextureMode("image");
}

async function showTexture(asset) {
  const blob = await (await api(`/api/assets/${asset.id}/preview`)).blob();
  if (!state.asset || state.asset.id !== asset.id) return;
  hideTexture();
  $("texture-img").src = URL.createObjectURL(blob);
  const set = textureSet(asset);
  const others = Object.values(set).filter((entry) => entry.asset.id !== asset.id).length;
  $("texture-caption").textContent = [asset.analyse_note || "texture",
    asset.preview && asset.preview.converted ? asset.preview.warning : "",
    others ? `${others} more map${others === 1 ? "" : "s"} of this set in the library (see Sphere)` : ""]
    .filter(Boolean).join(" - ");
  $("texture-view").hidden = false;
  $("viewport-hint").style.display = "none";
  await new Promise((resolve) => {
    const image = $("texture-img");
    if (image.complete) resolve();
    else { image.onload = resolve; image.onerror = resolve; }
  });
  setTextureMode("image");
}

function showHint(title, body) {
  $("hint-title").textContent = title;
  $("hint-body").textContent = body;
  $("viewport-hint").style.display = "";
}

/* The box around an object as it is drawn. A skinned mesh is where its bones put
 * it, and three.js works that out once, from bones it has not placed yet: a
 * character opened zoomed in on its legs, and Scale gave a size nobody could see
 * (23 Dec 2026). So the bones are placed first, and the mesh measured again. */
function boxOf(object) {
  object.updateWorldMatrix(true, false);
  object.updateMatrixWorld(true);          // updateWorldMatrix alone leaves the skin's bind matrix stale
  object.traverse((node) => {
    if (!node.isSkinnedMesh) return;
    node.computeBoundingBox();
    node.computeBoundingSphere();          // decides when it is off screen
  });
  return new THREE.Box3().setFromObject(object);
}

function frameObject(object) {
  const box = boxOf(object);
  if (box.isEmpty()) return;
  const size = box.getSize(new THREE.Vector3());
  const center = box.getCenter(new THREE.Vector3());
  const radius = Math.max(size.x, size.y, size.z) || 1;

  controls.target.copy(center);
  const distance = radius * 2.4;
  camera.position.set(center.x + distance * 0.7, center.y + distance * 0.5,
                      center.z + distance * 0.8);
  camera.near = Math.max(radius / 1000, 0.001);
  camera.far = radius * 100;
  camera.updateProjectionMatrix();
  controls.update();

  grid.position.set(center.x, box.min.y, center.z);
  grid.scale.setScalar(Math.max(radius / 4, 0.4));
}

/* Loading progress (10 Nov 2026). The developer's 1.08 million triangle test sculpt took
 * about 70 seconds to appear with nothing on screen; now the bar says how much
 * has arrived, then that the 3D view is being built. */
function showLoadProgress(text, fraction) {
  const box = $("load-progress");
  if (!box) return;
  if (text === null) { box.hidden = true; return; }
  box.hidden = false;
  $("load-progress-text").textContent = text;
  const bar = $("load-progress-bar");
  if (fraction === undefined || fraction === null) bar.removeAttribute("value");
  else bar.value = Math.max(0, Math.min(1, fraction));
}

const megabytesOf = (bytes) => `${(bytes / 1048576).toFixed(bytes < 10485760 ? 1 : 0)} MB`;

/* The response body as an ArrayBuffer, reporting progress as it arrives. */
async function readWithProgress(response, label) {
  const total = Number(response.headers.get("Content-Length")) || 0;
  if (!response.body || !response.body.getReader || total < 1048576) {
    return response.arrayBuffer();
  }
  const reader = response.body.getReader();
  const chunks = [];
  let received = 0;
  let shown = 0;
  for (;;) {
    const { done, value } = await reader.read();
    if (done) break;
    chunks.push(value);
    received += value.length;
    if (received - shown > 262144 || received === total) {
      shown = received;
      showLoadProgress(`Downloading ${label}: ${megabytesOf(received)} of ${megabytesOf(total)}`,
                       received / total);
      $("load-progress").dataset.shown = "download";   // read by the browser test
    }
  }
  const out = new Uint8Array(received);
  let offset = 0;
  for (const chunk of chunks) { out.set(chunk, offset); offset += chunk.length; }
  return out.buffer;
}

/* Let the browser paint the progress text before a long parse blocks it. */
const nextPaint = () => new Promise((resolve) =>
  requestAnimationFrame(() => requestAnimationFrame(resolve)));

const hasLight = (asset) => !!(asset && asset.preview && asset.preview.light);

/* Fetch and parse one asset's model (or one of its LODs) into an Object3D,
 * without touching the scene: loadModel shows it, the version compare ghosts it.
 * ``light`` asks for the server's lighter copy of a big model. */
async function fetchObject(asset, level, light = false) {
  const assetId = asset.id;
  const lod = level === "source" ? null
    : ((asset && asset.lods) || []).find((item) => item.level === level);
  const useLight = light && level === "source" && hasLight(asset);
  const fromPreview = level === "source" && previewType(asset) === "glb";
  const path = useLight ? `/api/assets/${assetId}/preview?light=1`
    : level !== "source" ? `/api/assets/${assetId}/lods/${level}/file`
    : fromPreview ? `/api/assets/${assetId}/preview` : `/api/assets/${assetId}/file`;
  const response = await api(path);
  const label = useLight ? "lighter preview" : level === "source" ? asset.filename : level;
  const buffer = await readWithProgress(response, label);
  const triangles = useLight ? asset.preview.light.triangles
    : level === "source" ? asset.triangles : (lod && lod.triangles);
  showLoadProgress(`Building the 3D view${triangles ? ` (${Number(triangles).toLocaleString()} triangles)` : ""}`,
                   null);
  await nextPaint();
  // The loader follows the stored file's real type. LODs used to be named
  // "<level>.gltf" whatever they were, so every LOD of an .obj failed with
  // "Unexpected token '#' ... is not valid JSON".
  const name = useLight ? "preview_light.glb"
    : level !== "source" ? (lod ? lod.file_path : `${level}.glb`)
    : fromPreview ? "preview.glb" : asset.filename;
  // Relative references (rock.bin, textures/wood.png) resolve inside the
  // asset's folder on the server. An empty base path asked for /rock.bin.
  const base = `/api/assets/${assetId}/files/`;

  let object;
  if (suffixOf(name) === ".obj") {
    const text = new TextDecoder().decode(buffer);
    const objLoader = new OBJLoader(manager);
    const library = level === "source" ? (text.match(/^mtllib\s+(.+?)\s*$/m) || [])[1] : null;
    if (library) {
      try {
        const mtl = await (await api(base + library.split("/").map(encodeURIComponent).join("/"))).text();
        const materials = new MTLLoader(manager).setResourcePath(base).parse(mtl, base);
        materials.preload();
        objLoader.setMaterials(materials);
      } catch (_) { /* no .mtl uploaded with it: draw it grey */ }
    }
    object = objLoader.parse(text);
  } else {
    const gltf = await new Promise((resolve, reject) =>
      gltfLoader.parse(buffer, base, resolve, reject));
    object = gltf.scene;
  }
  return object;
}

async function loadModel(assetId, level, light = false) {
  if (!state.asset || state.asset.id !== assetId) return;
  const useLight = light && level === "source" && hasLight(state.asset)
    && !state.fullDetail.has(assetId);
  let object;
  try {
    object = await fetchObject(state.asset, level, useLight);
  } finally {
    showLoadProgress(null);
  }
  if (!state.asset || state.asset.id !== assetId) {
    disposeObject(object);                 // the user moved on while this loaded
    return;
  }

  clearModel();
  $("viewport-hint").style.display = "none";
  state.showingLight = useLight;
  if (useLight) {
    const light = state.asset.preview.light;
    showPreviewWarning(`${Number(light.triangles).toLocaleString()} of `
      + `${Number(light.source_triangles).toLocaleString()} triangles, shape and colour only, `
      + "for a quick first look. The numbers on the right are the full model's.", "light");
  } else {
    showPreviewWarning(converted(state.asset)
      ? (state.asset.preview.warning || "Converted preview, not the original file.") : "");
  }
  $("full-detail").hidden = !useLight;
  // The same choice in the toolbar, both ways: a big model opens as its lighter
  // copy, and the full one (every triangle) is one click away - and back.
  const toggle = $("detail-toggle");
  toggle.hidden = !(level === "source" && hasLight(state.asset));
  toggle.textContent = useLight ? "Show full detail" : "Back to lighter preview";
  toggle.title = useLight
    ? `Load all ${Number(state.asset.preview.light.source_triangles).toLocaleString()} triangles (can take a while)`
    : "Show the lighter copy again: quicker to turn and zoom";
  const lodRow = (state.asset.lods || []).find((lod) => lod.level === level);
  const keepsMaterials = level === "source" || (lodRow && lodRow.origin !== "uploaded"
                                                && lodRow.engine === "shippable");
  const grey = keepsMaterials ? null
    : new THREE.MeshStandardMaterial({ color: 0x9ea3ad, metalness: 0.05, roughness: 0.7,
                                       name: "LOD preview (no materials)" });
  object.traverse((node) => {
    if (!node.isMesh) return;
    // Generated LODs and converted FBX previews carry positions only.
    if (node.geometry && !node.geometry.attributes.normal) node.geometry.computeVertexNormals();
    if (grey) node.material = grey;
    state.meshMaterials.set(node, node.material);
    const materials = Array.isArray(node.material) ? node.material : [node.material];
    materials.forEach((material) => {
      if (!state.originals.has(material)) {
        state.originals.set(material, {
          color: material.color ? material.color.clone() : null,
          map: material.map || null,
          metalness: material.metalness,
          roughness: material.roughness,
        });
      }
    });
  });

  state.sceneObjects.model = object;
  scene.add(object);
  frameObject(object);
  applyMaterialMode();
  drawNormals();
  drawScale();
  buildMaterialControls();
  refreshCollisionExport();
  updateReadout();
  await refreshCollisionOverlay();
  $("collision-derive").disabled = false;
  $("note-pin").disabled = false;
  renderPins();
}

/* - materials */

// One shared normal material for Geometry mode. Swapping whole materials keeps
// the originals untouched: the old code wrote a MeshNormalMaterial over each
// mesh, then tried to "restore" colour on it (it has none) - Textured threw
// "Cannot read properties of undefined (reading 'set')" and never came back.
const normalMaterial = new THREE.MeshNormalMaterial({ flatShading: false });

function applyMaterialMode() {
  const object = state.sceneObjects.model;
  if (!object) return;
  const mode = state.geometryMode && state.viewMode === "textured" ? "geometry" : state.viewMode;
  if (mode === "texel") buildTexelHeat(object);
  object.traverse((node) => {
    if (!node.isMesh || !state.meshMaterials.has(node)) return;
    const original = state.originalGeometries.get(node);
    if (original && node.geometry !== original && mode !== "texel") node.geometry = original;
    if (mode === "geometry") node.material = normalMaterial;
    else if (mode === "uv") node.material = node.geometry.attributes.uv ? uvMaterial : missingUvMaterial;
    else if (mode === "texel") {
      const heat = state.heatGeometries.get(node);
      if (heat) { node.geometry = heat; node.material = heatMaterial; }
      else node.material = missingUvMaterial;
    } else node.material = state.meshMaterials.get(node);
  });
  applyWireframe();
}

/* - inspection views (W4) */

// A numbered checker: stretched squares show stretched UVs, flipped numbers flipped ones.
const uvMaterial = (() => {
  const canvas = document.createElement("canvas");
  canvas.width = canvas.height = 512;
  const context = canvas.getContext("2d");
  for (let y = 0; y < 8; y += 1) {
    for (let x = 0; x < 8; x += 1) {
      context.fillStyle = (x + y) % 2 ? "#d9dde5" : "#4b5466";
      context.fillRect(x * 64, y * 64, 64, 64);
      context.fillStyle = (x + y) % 2 ? "#4b5466" : "#d9dde5";
      context.font = "bold 22px sans-serif";
      context.textAlign = "center";
      context.textBaseline = "middle";
      context.fillText(`${String.fromCharCode(65 + x)}${8 - y}`, x * 64 + 32, y * 64 + 32);
    }
  }
  const texture = new THREE.CanvasTexture(canvas);
  texture.colorSpace = THREE.SRGBColorSpace;
  texture.wrapS = texture.wrapT = THREE.RepeatWrapping;
  return new THREE.MeshBasicMaterial({ map: texture, name: "UV checker", side: THREE.DoubleSide });
})();
// Both sides: a floor or a card seen from behind must not vanish in an inspection view.
const missingUvMaterial = new THREE.MeshBasicMaterial({ color: 0xd04fbf, name: "no UVs",
                                                        side: THREE.DoubleSide });
const heatMaterial = new THREE.MeshBasicMaterial({ vertexColors: true, name: "texel density",
                                                   side: THREE.DoubleSide });
state.originalGeometries = new Map();

function textureEdge(material) {
  const map = material && material.map && material.map.image;
  const width = map && (map.naturalWidth || map.width);
  const height = map && (map.naturalHeight || map.height);
  return width >= 16 && height >= 16 ? Math.sqrt(width * height) : 0;
}

/* Per-face texel density, coloured against the asset's own median: green near
 * it, blue at half or less, red at double or more. Same maths as the gate's
 * [mesh] texel_density (G8): sqrt(UV area x texture pixels / surface area). */
function buildTexelHeat(object) {
  if (state.heatGeometries.size) return;
  const faces = [];
  object.updateMatrixWorld(true);
  let assumed = false;
  object.traverse((node) => {
    if (!node.isMesh || !state.meshMaterials.has(node)) return;
    const source = state.originalGeometries.get(node) || node.geometry;
    if (!source.attributes.uv) return;
    state.originalGeometries.set(node, source);
    const flat = source.index ? source.toNonIndexed() : source.clone();
    const position = flat.attributes.position;
    const uv = flat.attributes.uv;
    const materials = Array.isArray(state.meshMaterials.get(node))
      ? state.meshMaterials.get(node) : [state.meshMaterials.get(node)];
    let edge = textureEdge(materials[0]);
    if (!edge) { edge = 1024; assumed = true; }
    const a = new THREE.Vector3(), b = new THREE.Vector3(), c = new THREE.Vector3();
    const densities = new Float32Array(position.count / 3);
    for (let face = 0; face < position.count / 3; face += 1) {
      a.fromBufferAttribute(position, face * 3).applyMatrix4(node.matrixWorld);
      b.fromBufferAttribute(position, face * 3 + 1).applyMatrix4(node.matrixWorld);
      c.fromBufferAttribute(position, face * 3 + 2).applyMatrix4(node.matrixWorld);
      const world = b.clone().sub(a).cross(c.clone().sub(a)).length() / 2;
      const u0 = uv.getX(face * 3), v0 = uv.getY(face * 3);
      const uvArea = Math.abs((uv.getX(face * 3 + 1) - u0) * (uv.getY(face * 3 + 2) - v0)
        - (uv.getX(face * 3 + 2) - u0) * (uv.getY(face * 3 + 1) - v0)) / 2;
      densities[face] = world > 0 ? Math.sqrt(uvArea * edge * edge / world) : 0;
      faces.push(densities[face]);
    }
    flat.userData.densities = densities;
    state.heatGeometries.set(node, flat);
  });
  const sorted = faces.filter((value) => value > 0).sort((x, y) => x - y);
  const median = sorted.length ? sorted[Math.floor(sorted.length / 2)] : 0;
  const low = new THREE.Color(0x3d7bfd), mid = new THREE.Color(0x3ecf8e), high = new THREE.Color(0xff5a5a);
  for (const flat of state.heatGeometries.values()) {
    const colours = new Float32Array(flat.attributes.position.count * 3);
    const colour = new THREE.Color();
    flat.userData.densities.forEach((density, face) => {
      const t = median && density ? Math.max(-1, Math.min(1, Math.log2(density / median))) : -1;
      colour.copy(mid).lerp(t < 0 ? low : high, Math.abs(t));
      for (let corner = 0; corner < 3; corner += 1) colour.toArray(colours, (face * 3 + corner) * 3);
    });
    flat.setAttribute("color", new THREE.BufferAttribute(colours, 3));
  }
  state.texel = { median, assumed };
}

function clearInspection() {
  for (const [node, original] of state.originalGeometries) node.geometry = original;
  for (const heat of state.heatGeometries.values()) heat.dispose();
  state.heatGeometries.clear();
  state.originalGeometries.clear();
  state.texel = null;
  if (state.sceneObjects.normals) {
    disposeObject(state.sceneObjects.normals);
    state.sceneObjects.normals = null;
  }
  if (state.sceneObjects.scale) {
    disposeObject(state.sceneObjects.scale);
    state.sceneObjects.scale = null;
  }
  grid.visible = true;
}

function drawNormals() {
  if (state.sceneObjects.normals) {
    disposeObject(state.sceneObjects.normals);
    state.sceneObjects.normals = null;
  }
  const object = state.sceneObjects.model;
  if (!state.normals || !object) return;
  object.updateMatrixWorld(true);
  const box = boxOf(object);
  const length = box.getSize(new THREE.Vector3()).length() * 0.02 || 0.02;
  const points = [];
  const p = new THREE.Vector3(), n = new THREE.Vector3();
  const normalMatrix = new THREE.Matrix3();
  object.traverse((node) => {
    if (!node.isMesh || !state.meshMaterials.has(node)) return;
    const geometry = state.originalGeometries.get(node) || node.geometry;
    const position = geometry.attributes.position;
    const normal = geometry.attributes.normal;
    if (!position || !normal) return;
    normalMatrix.getNormalMatrix(node.matrixWorld);
    // At most ~20,000 lines in all, so a million-vertex mesh stays responsive.
    const step = Math.max(1, Math.ceil(position.count / 20000));
    for (let i = 0; i < position.count; i += step) {
      p.fromBufferAttribute(position, i).applyMatrix4(node.matrixWorld);
      n.fromBufferAttribute(normal, i).applyMatrix3(normalMatrix).normalize();
      points.push(p.x, p.y, p.z, p.x + n.x * length, p.y + n.y * length, p.z + n.z * length);
    }
  });
  const geometry = new THREE.BufferGeometry();
  geometry.setAttribute("position", new THREE.Float32BufferAttribute(points, 3));
  const lines = new THREE.LineSegments(geometry, new THREE.LineBasicMaterial({ color: 0x7aa2f7 }));
  state.sceneObjects.normals = lines;
  scene.add(lines);
}

function sizeOf(object) {
  return boxOf(object).getSize(new THREE.Vector3());
}

function drawScale() {
  if (state.sceneObjects.scale) {
    disposeObject(state.sceneObjects.scale);
    state.sceneObjects.scale = null;
  }
  grid.visible = !state.scale;
  const object = state.sceneObjects.model;
  if (!state.scale || !object) return;
  const box = boxOf(object);
  const size = box.getSize(new THREE.Vector3());
  const group = new THREE.Group();
  const skin = new THREE.MeshStandardMaterial({ color: 0x9ea3ad, roughness: 0.8 });
  // A 1.8 m reference person: 1.44 m body, 0.18 m head, standing on the floor.
  const body = new THREE.Mesh(new THREE.CylinderGeometry(0.18, 0.2, 1.44, 16), skin);
  body.position.y = 0.72;
  const head = new THREE.Mesh(new THREE.SphereGeometry(0.18, 16, 12), skin);
  head.position.y = 1.62;
  const person = new THREE.Group();
  person.add(body, head);
  person.position.set(box.max.x + 0.6, box.min.y, (box.min.z + box.max.z) / 2);
  group.add(person);
  const extent = Math.ceil(Math.max(size.x, size.z, 2) + 4);
  const metres = new THREE.GridHelper(extent * 2, extent * 2, 0x3a4658, 0x232b38);
  metres.position.set((box.min.x + box.max.x) / 2, box.min.y, (box.min.z + box.max.z) / 2);
  group.add(metres);
  state.sceneObjects.scale = group;
  scene.add(group);
}

function setViewMode(mode) {
  state.viewMode = mode;
  state.geometryMode = mode === "geometry";
  for (const [id, value] of [["mode-textured", "textured"], ["mode-geometry", "geometry"],
                             ["mode-uv", "uv"], ["mode-texel", "texel"]]) {
    $(id).classList.toggle("active", mode === value);
  }
  applyMaterialMode();
  updateReadout();
}

function applyWireframe() {
  const object = state.sceneObjects.model;
  if (!object) return;
  object.traverse((node) => {
    if (!node.isMesh) return;
    const materials = Array.isArray(node.material) ? node.material : [node.material];
    materials.forEach((material) => {
      if ("wireframe" in material) material.wireframe = state.wireframe;
    });
  });
  normalMaterial.wireframe = state.wireframe;
}

/* - collision */

function collisionLines(kind, data) {
  const group = new THREE.Group();
  const style = { color: 0xe0af68, transparent: true, opacity: 0.9 };

  if (kind === "box" && data.min && data.max) {
    const box = new THREE.Box3(
      new THREE.Vector3().fromArray(data.min),
      new THREE.Vector3().fromArray(data.max));
    const size = box.getSize(new THREE.Vector3());
    const center = box.getCenter(new THREE.Vector3());
    const helper = new THREE.LineSegments(
      new THREE.EdgesGeometry(new THREE.BoxGeometry(size.x, size.y, size.z)),
      new THREE.LineBasicMaterial(style));
    helper.position.copy(center);
    group.add(helper);
  } else if (kind === "sphere" && data.center && data.radius) {
    const helper = new THREE.Mesh(
      new THREE.SphereGeometry(data.radius, 24, 16),
      new THREE.MeshBasicMaterial(Object.assign({ wireframe: true }, style)));
    helper.position.fromArray(data.center);
    group.add(helper);
  } else if (kind === "hull" && Array.isArray(data.points)) {
    try {
      const points = data.points.map((p) => new THREE.Vector3().fromArray(p));
      const geometry = new ConvexGeometry(points);
      group.add(new THREE.Mesh(geometry,
        new THREE.MeshBasicMaterial(Object.assign({ wireframe: true }, style))));
    } catch (error) {
      console.warn("cannot build hull preview:", error);
    }
  }
  return group;
}

async function refreshCollisionOverlay() {
  disposeObject(state.sceneObjects.collision);
  state.sceneObjects.collision = null;
  if (!state.asset) {
    $("collision-info").innerHTML = '<div class="empty">No asset selected.</div>';
    return;
  }
  $("collision-info").innerHTML = "";
  const collision = state.asset.collision;
  if (!collision) {
    $("collision-info").innerHTML =
      '<div class="empty">No proxy yet. Pick a type and rebuild.</div>';
    return;
  }
  renderCollisionInfo(collision);
  if (!state.collision || !state.sceneObjects.model) return;
  const group = collisionLines(collision.kind, collision.data);
  state.sceneObjects.collision = group;
  scene.add(group);
}

function renderCollisionInfo(collision) {
  const rows = [];
  const push = (k, v) => rows.push(
    `<div class="row"><span class="k">${k}</span><span class="v">${v}</span></div>`);
  push("type", collision.kind);
  if (collision.kind === "box") {
    const size = collision.data.max.map((v, i) => (v - collision.data.min[i]).toFixed(3));
    const volume = size.reduce((a, b) => a * Number(b), 1);
    push("size", size.join(" - "));
    push("volume", volume.toFixed(3));
  } else if (collision.kind === "sphere") {
    push("radius", Number(collision.data.radius).toFixed(3));
    push("volume", (4 / 3 * Math.PI * Math.pow(collision.data.radius, 3)).toFixed(3));
  } else {
    push("points", collision.data.points.length);
  }
  push("created", collision.created_at.replace("T", " "));
  $("collision-info").innerHTML = `<div class="kv">${rows.join("")}</div>`;
}

/* - assets */

function fmt(n) { return Number(n || 0).toLocaleString(); }

// "FAILED" from the CLI and "failed" from AssetHealth are the same verdict.
const verdictOf = (asset) => String((asset && asset.verdict_status) || "").trim().toLowerCase();

async function refreshAssets() {
  const data = await json("/api/assets");
  state.assets = data.assets || [];
  const list = $("asset-list");
  if (!state.assets.length) {
    list.innerHTML = '<div class="empty">Nothing uploaded yet.<br>'
      + "Drop meshes, textures or source files anywhere.</div>";
    return;
  }
  list.innerHTML = "";
  // Textures uploaded on their own have a tab to themselves: they are checked
  // like everything else, but nobody reviews one apart from its model, and a
  // bake's four of them buried the model in the list. A failed one still shows
  // under "Needs attention", so it cannot be missed.
  const isTexture = (asset) => asset.kind === "texture";
  // Every row is drawn; the filter hides rows (applyVerdictFilter), so a click
  // on another filter needs no fetch.
  const visible = state.assets;
  const textures = state.assets.filter(isTexture);
  const failedTextures = textures.filter((asset) => verdictOf(asset) === "failed").length;
  const tab = $("filter-textures");
  if (tab) {
    tab.textContent = textures.length
      ? `Textures ${textures.length}${failedTextures ? ` (${failedTextures} failed)` : ""}`
      : "Textures";
    tab.classList.toggle("has-failed", failedTextures > 0);
  }
  visible.forEach((asset) => {
    const element = document.createElement("div");
    element.className = "asset" + (state.asset && state.asset.id === asset.id ? " active" : "");
    element.dataset.id = asset.id;
    element.dataset.verdict = asset.kind === "broken" && !verdictOf(asset) ? "failed" : verdictOf(asset);
    element.dataset.review = asset.review_status || "";
    element.dataset.kind = asset.kind || "";
    // An unverified format (.blend, .max, .ma) has no triangle count at all.
    // Printing "0 tris" would read as a cheap mesh rather than an unmeasured
    // one, so it is named as unmeasured and its reason moved into the tooltip.
    const unverified = asset.kind === "unverified" || asset.kind === "broken";
    const heavy = unverified ? ""
      : (asset.triangle_count > 50000 ? ' <span class="bad">!</span>' : "");
    const suffix = asset.filename.includes(".")
      ? asset.filename.slice(asset.filename.lastIndexOf(".")) : "";
    const geometry = asset.kind === "broken"
      ? `<span class="bad" title="${escapeHtml(asset.analyse_note || "")}">broken ${escapeHtml(suffix)}</span>`
      : unverified
      ? `<span title="${escapeHtml(asset.analyse_note || "needs a DCC to measure")}">`
        + `unmeasured ${escapeHtml(suffix)}</span>`
      : asset.kind === "texture"
        ? `texture  ${escapeHtml((asset.analyse_note || "").replace(/ texture$/, ""))}`
        : `${fmt(asset.triangle_count)} tris · ${fmt(asset.vertex_count)} verts · `
          + `${asset.material_slots} mat${heavy}`;
    // Straight from AssetHealth: reviewers should never have to open the
    // dashboard in another tab to know what they are looking at.
    const verdict = verdictOf(asset) === "failed"
      ? '<span class="verdict failed" title="AssetHealth: failed">FAILED</span>'
      : verdictOf(asset) === "passed"
        ? '<span class="verdict passed" title="AssetHealth: passed">PASSED</span>' : "";
    element.innerHTML =
      `<div class="name">${verdict}${escapeHtml(asset.filename)}</div>`
      + `<div class="meta">${geometry}</div>`
      + `<div class="meta">${asset.lod_count} LOD · ${asset.note_count} note`
      + `${asset.note_count === 1 ? "" : "s"}`
      + (asset.version_count > 1 ? `  <span class="ver">v${asset.version}</span>` : "")
      + (asset.review_status ? `  <span class="review-chip ${escapeHtml(asset.review_status)}">`
        + `${escapeHtml(REVIEW_LABELS[asset.review_status] || asset.review_status)}</span>` : "")
      + "</div>";
    element.addEventListener("click", () => selectAsset(asset.id));
    list.appendChild(element);
  });
  const stats = await json("/api/stats");
  // Measured and unverified are reported apart: the triangle total only covers
  // assets something actually counted, so it can never look artificially cheap.
  const unmeasured = stats.unverified
    ? ` · ${stats.unverified} unmeasured (not in the tri total)` : "";
  const broken = stats.broken ? ` · ${stats.broken} broken` : "";
  $("stats").textContent =
    `${stats.assets} asset${stats.assets === 1 ? "" : "s"} · ${fmt(stats.triangles)} tris · `
    + `${stats.lods} LOD${stats.lods === 1 ? "" : "s"} · `
    + `${stats.notes} note${stats.notes === 1 ? "" : "s"}${unmeasured}${broken}`;
}

function waitForModel(timeout = 15000, previous = null) {
  const started = performance.now();
  return new Promise((resolve) => {
    const tick = () => {
      const model = state.sceneObjects.model;
      if ((model && model !== previous) || performance.now() - started > timeout) resolve();
      else setTimeout(tick, 50);
    };
    tick();
  });
}

async function selectAsset(id) {
  const seq = ++state.selectSeq;
  let asset;
  try {
    asset = await json(`/api/assets/${id}`);
  } catch (error) {
    if (seq === state.selectSeq) $("status").textContent = `error: ${error.message}`;
    return;
  }
  if (seq !== state.selectSeq) return;     // a newer click already took over

  state.asset = asset;
  state.level = "source";
  clearModel();
  buildLodButtons();
  renderLodList();
  setLodTools(asset);
  $("lod-progress").textContent = "";
  renderNotes();
  showVerdict(asset);
  renderReview(asset);
  updateReadout();
  refreshCollisionExport();
  await refreshCollisionOverlay();
  // Notes work for every asset: an unmeasured .blend is exactly the one a
  // reviewer needs to comment on.
  $("note-submit").disabled = false;
  $("note-text").disabled = false;
  $("collision-derive").disabled = true;    // needs a model on screen
  refreshAssets().catch(() => {});

  if (previewType(asset) === "image") {
    try {
      await showTexture(asset);
      if (seq === state.selectSeq) $("status").textContent = asset.filename;
    } catch (error) {
      if (seq === state.selectSeq) showHint(`${asset.filename} could not be displayed`, error.message);
    }
    return;
  }
  if (!previewable(asset)) {
    const missing = (asset.missing || []).map((uri) => uri.split(/[\\/]/).pop());
    let title = `${asset.filename}: no 3D preview`;
    let what;
    if (asset.kind === "broken") {
      title = `${asset.filename} is broken`;
      what = `${asset.analyse_note || "The file cannot be read."} Re-export it from the DCC.`;
    } else if (missing.length && asset.kind === "unverified") {
      title = `${asset.filename} is waiting for its files`;
      what = `It needs ${missing.join(", ")}. With this asset selected, drop those files `
        + "here (or use Upload asset) to add them to it.";
    } else if (asset.kind === "texture") {
      what = `${asset.analyse_note || "texture"} - no browser preview for this format.`;
    } else {
      what = asset.kind === "unverified"
        ? (asset.analyse_note || "This format cannot be measured or drawn here.")
        : `${suffixOf(asset.filename)} files are measured but not drawn in the browser.`;
    }
    showHint(title, `${what} Its numbers, collision and notes are on the right.`);
    $("status").textContent = `${asset.filename} (${asset.kind === "broken" ? "broken" : "no 3D preview"})`;
    return;
  }
  showHint(`Loading ${asset.filename}`, "");
  $("status").textContent = `loading ${asset.filename}`;
  try {
    await loadModel(asset.id, "source", true);
    if (seq === state.selectSeq) $("status").textContent = asset.filename;
  } catch (error) {
    if (seq !== state.selectSeq) return;
    clearModel();
    showHint(`${asset.filename} could not be displayed`, error.message);
    $("status").textContent = `${asset.filename}: could not display it`;
  }
}

/* Re-read the selected asset without reloading its model (notes, collision,
 * LOD list): reloading reset the camera every time a note was added. */
async function refreshSelected() {
  if (!state.asset) return;
  const id = state.asset.id;
  const asset = await json(`/api/assets/${id}`);
  if (!state.asset || state.asset.id !== id) return;
  state.asset = asset;
  if (!asset.lods.some((lod) => lod.level === state.level)) state.level = "source";
  buildLodButtons();
  renderLodList();
  setLodTools(asset);
  renderNotes();
  updateReadout();
  showVerdict(asset);
  renderReview(asset);
  await refreshCollisionOverlay();
  refreshAssets().catch(() => {});
}

function clearSelection() {
  state.selectSeq += 1;
  state.asset = null;
  state.level = "source";
  clearModel();
  $("lod-buttons").innerHTML = "";
  renderLodList();
  setLodTools(null);
  $("lod-progress").textContent = "";
  renderNotes();
  showVerdict(null);
  renderReview(null);
  updateReadout();
  refreshCollisionExport();
  refreshCollisionOverlay().catch(() => {});
  $("note-submit").disabled = true;
  $("collision-derive").disabled = true;
  showHint("No asset loaded", "Pick one from the library, or drop a file here to upload it.");
}

function buildLodButtons() {
  const container = $("lod-buttons");
  container.innerHTML = "";
  const levels = [{ level: "source", label: "Source" }].concat(
    (state.asset.lods || []).map((lod) => ({
      level: lod.level,
      label: `${lod.level}  ${fmt(lod.triangle_count)}`,
      warning: lod.warning || "",
    })));
  levels.forEach((item) => {
    const button = document.createElement("button");
    button.className = "chip" + (item.level === state.level ? " active" : "")
      + (item.warning ? " warned" : "");
    button.dataset.level = item.level;
    button.textContent = item.label;
    if (item.warning) button.title = item.warning;
    button.addEventListener("click", async () => {
      state.level = item.level;
      Array.from(container.children).forEach((child) =>
        child.classList.toggle("active", child === button));
      try {
        await loadModel(state.asset.id, item.level, true);
        $("status").textContent = `${state.asset.filename}  ${item.level === "source" ? "" : item.level}`;
      } catch (error) {
        clearModel();
        showHint(`${item.level} could not be displayed`, error.message);
        $("status").textContent = `error: ${error.message}`;
      }
    });
    container.appendChild(button);
  });
}

/* - LOD ladder: list, generate, upload, delete */

function renderLodList() {
  const host = $("lod-list");
  const asset = state.asset;
  if (!asset) {
    host.innerHTML = '<div class="empty">No asset selected.</div>';
    return;
  }
  const lods = asset.lods || [];
  if (!lods.length) {
    host.innerHTML = '<div class="empty">No LODs yet. Generate them or upload your own.</div>';
    return;
  }
  host.innerHTML = "";
  lods.forEach((lod) => {
    const share = asset.triangle_count
      ? `${(lod.triangle_count / asset.triangle_count * 100).toFixed(1)}%` : "-";
    const row = document.createElement("div");
    row.className = "lod-row";
    row.dataset.level = lod.level;
    const shippable = lod.origin !== "uploaded" && lod.engine === "shippable";
    const kind = lod.origin === "uploaded" ? "uploaded"
      : shippable ? `<span class="ship" title="UVs, normals and materials kept; largest surface change">`
        + `shippable &plusmn;${(Number(lod.error_m || 0) * 1000).toFixed(2)} mm</span>`
      : `<span title="Judges cost only: no UVs, normals or materials">preview only</span>`;
    const token = state.token ? `?token=${encodeURIComponent(state.token)}` : "";
    row.innerHTML =
      `<span class="lvl">${escapeHtml(lod.level)}</span>`
      + `<span class="meta">${fmt(lod.triangle_count)} tris - ${share}</span>`
      + `<a class="chip get" download href="/api/assets/${asset.id}/lods/${lod.level}/file${token}" `
      + `title="Download ${escapeHtml(lod.level)}">&darr;</a>`
      + `<button class="chip del" type="button" title="Delete ${escapeHtml(lod.level)}">x</button>`
      + `<span class="kind">${kind}</span>`
      + (lod.warning ? `<span class="warn">${escapeHtml(lod.warning)}</span>` : "")
      + (lod.lod_note ? `<span class="warn">${escapeHtml(lod.lod_note)}</span>` : "");
    row.querySelector(".del").addEventListener("click", async () => {
      try {
        const wasViewing = state.level === lod.level;
        await api(`/api/assets/${asset.id}/lods/${lod.level}`, { method: "DELETE" });
        await refreshSelected();
        if (wasViewing && state.asset && previewable(state.asset)) {
          await loadModel(state.asset.id, "source", true);    // back to the source
        }
        $("status").textContent = `${lod.level} deleted`;
      } catch (error) { $("status").textContent = `error: ${error.message}`; }
    });
    host.appendChild(row);
  });
}

/* Polypaint (9 Nov 2026): a ZBrush .obj whose colour is per vertex can be baked
 * into a game asset - a reduced .glb with UVs, a BaseColor texture and (10 Nov)
 * a normal map. "N64 style" fills in ~1,200 tris, 64 px, 16 colours, no normal
 * map; any of them can still be changed before baking. */
const BAKE_PRESETS = {
  "": { triangles: "30000", texture: "2048", normal: true, colours: "0", face: false, head: "0",
        paint: false },
  n64: { triangles: "1200", texture: "64", normal: false, colours: "16", face: true, head: "0",
         paint: true },
  // 12 Nov 2026: the Expansion Pak - more textures in memory, for a character
  // with little else on screen. Unlocks 3,000-4,000 tris and the face layouts.
  "n64-pak": { triangles: "3000", texture: "64", normal: false, colours: "16", face: true,
               head: "0.6", layout: "eyes-mirror", body: "1", paint: true },
};

/* The preset sent: N64 style with the Expansion Pak ticked is n64-pak. */
function bakePreset() {
  const preset = $("bake-preset").value;
  return preset === "n64" && $("bake-pak").checked ? "n64-pak" : preset;
}

/* The Expansion Pak box shows with N64 style; ticked, it opens the choices a
 * game without it has no memory for. */
function showBakePak() {
  const n64 = $("bake-preset").value === "n64";
  const pak = n64 && $("bake-pak").checked;
  $("bake-pak-label").hidden = !n64;
  $("bake-pak-row").hidden = !pak;
  document.querySelectorAll("#bake-triangles .pak-only").forEach((option) => {
    option.hidden = !pak;
    option.disabled = !pak;
  });
  if (!pak && ["3000", "4000"].includes($("bake-triangles").value)) {
    $("bake-triangles").value = "1200";
  }
}

function applyBakePreset() {
  showBakePak();
  const chosen = BAKE_PRESETS[bakePreset()] || BAKE_PRESETS[""];
  $("bake-triangles").value = chosen.triangles;
  $("bake-texture").value = chosen.texture;
  $("bake-normal").checked = chosen.normal;
  $("bake-colours").value = chosen.colours;
  $("bake-face").checked = chosen.face;
  $("bake-head").value = chosen.head;
  $("bake-paint").checked = chosen.paint;
  if (chosen.layout) $("bake-face-layout").value = chosen.layout;
  if (chosen.body) $("bake-body").value = chosen.body;
}

/* ", face, eyeballs and 10 fingers rebuilt" - what the bake built afresh. */
function rebuiltParts(made) {
  const parts = [];
  if (!made) return "";
  if (made.face) parts.push("face");
  if (made.eyes) parts.push(made.eyes > 1 ? "eyeballs" : "1 eyeball");
  if (made.ears) parts.push(made.ears > 1 ? "ears" : "1 ear");
  if (made.fingers) parts.push(`${made.fingers} finger${made.fingers > 1 ? "s" : ""}`);
  if (made.joints) parts.push(`${made.joints} joint${made.joints > 1 ? "s" : ""}`);
  if (!parts.length) return "";
  const last = parts.pop();
  return `, ${parts.length ? `${parts.join(", ")} and ` : ""}${last} rebuilt`;
}

async function bakePolypaint() {
  const asset = state.asset;
  if (!asset) return;
  $("bake-run").disabled = true;
  $("bake-progress").textContent = "queued";
  try {
    const settings = { triangles: Number($("bake-triangles").value),
                       texture: Number($("bake-texture").value),
                       normal_map: $("bake-normal").checked,
                       colours: Number($("bake-colours").value),
                       face_texture: $("bake-face").checked,
                       painted_parts: $("bake-paint").checked,
                       head_share: Number($("bake-head").value),
                       rebuild: $("bake-rebuild").checked,
                       skip_materials: Array.from(
                         document.querySelectorAll("#bake-skip input:checked"),
                         (box) => box.value),
                       preset: bakePreset() };
    if (!$("bake-pak-row").hidden) {
      settings.face_layout = $("bake-face-layout").value;
      settings.body_textures = Number($("bake-body").value);
    }
    const response = await api(`/api/assets/${asset.id}/bake-polypaint`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(settings),
    });
    let job = (await response.json()).job;
    while (job.state === "queued" || job.state === "running") {
      $("bake-progress").textContent = describeJob(job, "");
      await new Promise((resolve) => setTimeout(resolve, 500));
      job = await json(`/api/jobs/${job.id}`);
    }
    if (job.state === "failed") throw new Error(job.error || "the bake failed");
    const result = job.result || {};
    const made = result.asset || {};
    await refreshAssets().catch(() => {});
    if (made.id) await selectAsset(made.id);
    setStatus(`${made.filename || "game asset"}: ${fmt(result.triangles || 0)} tris from `
      + `${fmt(result.source_triangles || 0)}, ${result.texture_size}px `
      + `${result.normal_map ? "BaseColor + Normal" : "BaseColor"}`
      + `${result.colours ? ` in ${result.colours} colours` : ""}`
      + `${result.face_texture ? " + a face texture" : ""}`
      + `${result.face_layout && result.face_layout !== "single" ? ` (${result.face_layout})` : ""}`
      + `${result.body_textures > 1 ? " + a second body texture" : ""}`
      + `${result.head_share ? `, head ${Math.round(result.head_share * 100)}% of tris` : ""}`
      + `${rebuiltParts(result.rebuilt)}, `
      + `${result.seconds} s`);
    // What the bake made, left out or fell back on, one point a line.
    $("bake-progress").textContent = (result.notes || []).map((line) => `- ${line}`).join("\n");
  } catch (error) {
    $("bake-progress").textContent = `error: ${error.message}`;
  } finally {
    $("bake-run").disabled = false;
  }
}

function setLodTools(asset) {
  // Polypaint, vertex colours or textures: any of them can be baked (12 Nov 2026:
  // textured models too, their materials' textures into one).
  const bake = asset && asset.preview ? (asset.preview.bake || (asset.preview.polypaint ? "polypaint" : "")) : "";
  $("bake-tools").hidden = !bake;
  // A textured model's materials, each with a box to leave it out: a rip
  // can carry an outline shell over the body, a helmet or a weapon.
  const materials = (asset && asset.preview && asset.preview.materials) || [];
  $("bake-skip-row").hidden = !(bake === "texture" && materials.length > 1);
  const skipBox = $("bake-skip");
  // A refresh of the same asset keeps what was ticked.
  const kept = skipBox.dataset.asset === String(asset && asset.id)
    ? new Set(Array.from(skipBox.querySelectorAll("input:checked"), (box) => box.value))
    : new Set();
  skipBox.dataset.asset = String(asset && asset.id);
  skipBox.textContent = "";
  for (const material of materials) {
    const label = document.createElement("label");
    label.className = "check";
    const box = document.createElement("input");
    box.type = "checkbox";
    box.value = material.name;
    box.checked = kept.has(material.name);
    label.append(box, ` ${material.name}${material.texture ? ` (${material.texture})` : ""}`);
    skipBox.append(label);
  }
  if (bake) {
    const textured = bake === "texture";
    $("bake-title").textContent = textured ? "Bake" : "Polypaint";
    $("bake-about").textContent = textured
      ? "Bake this model into a game asset: reduced to the triangles below, its textures "
        + "(every material) baked into one BaseColor texture, added to the library."
      : "This sculpt's colour is stored per vertex. Bake it into a game asset: a reduced .glb "
        + "with UVs, a BaseColor texture and a normal map, added to the library.";
  }
  const measured = !!asset && asset.kind === "mesh";
  $("lod-generate").disabled = !(measured && previewable(asset)) || state.lodJob !== null;
  $("lod-upload").disabled = !measured;
  $("lod-upload-label").classList.toggle("disabled", !measured);
  $("asset-delete").disabled = !asset;
  disarmDelete();
}

/* How a background job reads in one line (10 Nov 2026: a Shippable LOD of
 * The test sculpt said "generating LOD1 (1 of 3)" for minutes with nothing moving, and
 * The developer gave up after 25). */
function minutesSeconds(seconds) {
  const s = Math.max(0, Math.round(seconds));
  return s >= 60 ? `${Math.floor(s / 60)} min ${String(s % 60).padStart(2, "0")} s` : `${s} s`;
}

function describeJob(job, verb) {
  if (job.cancelling) return "cancelling...";
  if (job.state === "queued") {
    const waiting = job.waiting_for;
    return waiting
      ? `waiting: a ${waiting.kind === "bake" ? "bake" : "LOD job"} for asset ${waiting.asset_id} `
        + `is running first (yours is number ${job.queue_position} in the queue)`
      : "queued";
  }
  const percent = job.fraction ? ` ${Math.floor(job.fraction * 100)}%` : "";
  const left = job.eta_s !== null && job.eta_s !== undefined
    ? ` - about ${minutesSeconds(job.eta_s)} left` : "";
  const what = job.detail || (job.level
    ? `${verb}${job.level} (${job.step} of ${job.steps})` : `${verb || "working"}`.trim());
  return `${what}${percent}${left}`;
}

async function cancelLodJob() {
  if (!state.lodJob) return;
  $("lod-cancel").disabled = true;
  try {
    await api(`/api/jobs/${state.lodJob}/cancel`, { method: "POST" });
  } catch (error) {
    $("lod-progress").textContent = `could not cancel: ${error.message}`;
  }
}

async function generateLods() {
  if (!state.asset) return;
  const asset = state.asset;
  const ratios = $("lod-preset").value.split(",").map(Number);
  $("lod-generate").disabled = true;
  $("lod-progress").textContent = "queued";
  $("lod-bar").removeAttribute("value");
  $("lod-cancel").disabled = false;
  try {
    const response = await api(`/api/assets/${asset.id}/lods?async=1`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ ratios, shippable: $("lod-shippable").checked }),
    });
    let job = (await response.json()).job;
    state.lodJob = job.id;
    $("lod-job-row").hidden = false;
    while (job.state === "queued" || job.state === "running") {
      $("lod-progress").textContent = describeJob(job, "generating ")
        + (job.warning ? ` - ${job.warning}` : "");
      if (job.fraction) $("lod-bar").value = job.fraction;
      await new Promise((resolve) => setTimeout(resolve, 400));
      job = await json(`/api/jobs/${job.id}`);
    }
    if (job.state === "cancelled") {
      $("lod-progress").textContent = "cancelled - nothing was changed";
      return;
    }
    if (job.state === "failed") throw new Error(job.error || "LOD generation failed");
    if (state.asset && state.asset.id === asset.id) {
      await refreshSelected();             // the buttons and list first, then the message
    }
    const made = ((job.result && job.result.lods) || []).filter((lod) => lod.origin !== "uploaded");
    const warned = made.filter((lod) => lod.warning).length;
    $("lod-progress").textContent = `${made.length} LOD${made.length === 1 ? "" : "s"} generated`
      + (warned ? ` - ${warned} save${warned === 1 ? "s" : ""} nothing over the level above` : "");
  } catch (error) {
    $("lod-progress").textContent = `error: ${error.message}`;
  } finally {
    state.lodJob = null;
    $("lod-job-row").hidden = true;
    setLodTools(state.asset);
  }
}

async function uploadLodFile(file, level, asset = state.asset) {
  if (!asset) return null;
  checkUploadSize(file);
  const query = new URLSearchParams({ filename: file.name });
  const response = await api(`/api/assets/${asset.id}/lods/${level}?${query}`, {
    method: "POST",
    headers: { "Content-Type": "application/octet-stream" },
    body: file,
  });
  return (await response.json()).lods;
}

let deleteTimer = null;
function disarmDelete() {
  const button = $("asset-delete");
  button.classList.remove("armed");
  button.textContent = "Delete asset";
  if (deleteTimer) clearTimeout(deleteTimer);
  deleteTimer = null;
}

async function deleteSelected() {
  const button = $("asset-delete");
  if (!state.asset) return;
  if (!button.classList.contains("armed")) {
    // Two clicks, no dialog: a stray click cannot delete an asset.
    button.classList.add("armed");
    button.textContent = `Click again to delete ${state.asset.filename}`;
    deleteTimer = setTimeout(disarmDelete, 4000);
    return;
  }
  const asset = state.asset;
  disarmDelete();
  try {
    await api(`/api/assets/${asset.id}`, { method: "DELETE" });
    clearSelection();
    await refreshAssets();
    $("status").textContent = `${asset.filename} deleted`;
  } catch (error) {
    $("status").textContent = `error: ${error.message}`;
  }
}

function updateReadout() {
  const asset = state.asset;
  if (!asset) { $("readout").textContent = ""; return; }
  const lod = (asset.lods || []).find((item) => item.level === state.level);
  const tris = lod ? lod.triangle_count : asset.triangle_count;
  const verts = lod ? lod.vertex_count : asset.vertex_count;
  const share = lod && asset.triangle_count
    ? `${(tris / asset.triangle_count * 100).toFixed(1)}% of source` : "";
  const geometry = asset.kind === "broken"
    ? "<span>broken - cannot be read</span>"
    : asset.kind === "unverified"
    ? "<span>unmeasured - no triangle count</span>"
    : asset.kind === "texture"
      ? `<span>${escapeHtml(asset.analyse_note || "texture")}</span>`
    : `<span>${fmt(tris)} tris</span><span>${fmt(verts)} verts</span>`
      + (share ? `<span>${share}</span>` : "");
  const lodNote = !lod ? ""
    : (lod.origin === "uploaded" ? "<span>your LOD (uploaded)</span>"
      : lod.engine === "shippable"
        ? `<span>shippable LOD - UVs, normals and materials kept; surface within `
          + `${(Number(lod.error_m || 0) * 1000).toFixed(2)} mm</span>`
      : "<span>generated preview LOD - no UVs or materials</span>")
      + (lod.warning ? `<span class="bad">${escapeHtml(lod.warning)}</span>` : "");
  const model = state.sceneObjects.model;
  const size = state.scale && model ? sizeOf(model) : null;
  const inspect = (size ? `<span>size ${size.x.toFixed(2)} x ${size.y.toFixed(2)} x `
      + `${size.z.toFixed(2)} m (person: 1.8 m)</span>` : "")
    + (state.viewMode === "texel" && state.texel
      ? (state.texel.median
        ? `<span>texel density: median ${fmt(Math.round(state.texel.median))} px/m`
          + `${state.texel.assumed ? " (assuming a 1024 texture)" : ""}; `
          + "blue = half or less, red = double or more</span>"
        : "<span>texel density: no UVs (pink)</span>") : "")
    + (state.viewMode === "uv" ? "<span>UV checker: stretched squares = stretched UVs; pink = no UVs</span>" : "");
  $("readout").innerHTML =
    `<span>${state.level === "source" ? "source" : state.level}</span>`
    + geometry + lodNote + inspect
    + `<span>uploaded ${escapeHtml(asset.uploaded_at.slice(0, 16).replace("T", " "))}</span>`
    + `<span>by ${escapeHtml(asset.uploader || "unknown")}</span>`;
}

/* - notes */

function escapeHtml(text) {
  return String(text).replace(/[&<>"']/g, (ch) => ({
    "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;",
  }[ch]));
}

/* Deliberately tiny: escape everything first, then re-introduce only the
 * constructs a note needs. No raw HTML ever reaches the DOM from a note. */
function renderMarkdown(text) {
  const escaped = escapeHtml(text);
  const lines = escaped.split(/\r?\n/);
  const out = [];
  let listOpen = false;
  for (const line of lines) {
    const item = line.match(/^\s*[-*]\s+(.*)$/);
    if (item) {
      if (!listOpen) { out.push("<ul>"); listOpen = true; }
      out.push(`<li>${inline(item[1])}</li>`);
      continue;
    }
    if (listOpen) { out.push("</ul>"); listOpen = false; }
    out.push(line.trim() ? `<div>${inline(line)}</div>` : "");
  }
  if (listOpen) out.push("</ul>");
  return out.join("");
}

function inline(text) {
  return text
    .replace(/\*\*([^*]+)\*\*/g, "<strong>$1</strong>")
    .replace(/`([^`]+)`/g, "<code>$1</code>");
}

/* - per-material instruments */

function buildMaterialControls() {
  const host = $("materials");
  host.innerHTML = "";
  const entries = [];
  if (state.sceneObjects.model) {
    state.sceneObjects.model.traverse((child) => {
      if (!child.isMesh || !child.material) return;
      // The asset's own materials, whatever view mode is drawing it right now.
      const own = state.meshMaterials.get(child) || child.material;
      const list = Array.isArray(own) ? own : [own];
      for (const material of list) {
        if (!material || entries.some((entry) => entry.material === material)) continue;
        entries.push({ material, name: material.name || `material ${entries.length}` });
      }
    });
  }
  if (!entries.length) {
    host.innerHTML = '<div class="empty">No materials on this asset.</div>';
    return;
  }

  for (const entry of entries) {
    const base = state.originals.get(entry.material) || {};
    const roughness = Number(base.roughness ?? entry.material.roughness ?? 0.5);
    const row = document.createElement("div");
    row.className = "mat";
    row.innerHTML =
      `<div class="mat-name" title="${escapeHtml(entry.name)}">${escapeHtml(entry.name)}</div>
       <label class="mat-row">exposure
         <input type="range" min="0.1" max="3" step="0.05" value="1" data-kind="exposure">
         <span class="val">1.00</span></label>
       <label class="mat-row">roughness
         <input type="range" min="0" max="1" step="0.01" value="${roughness.toFixed(2)}" data-kind="roughness">
         <span class="val">${roughness.toFixed(2)}</span></label>`;

    for (const input of row.querySelectorAll("input")) {
      input.addEventListener("input", () => {
        const value = Number(input.value);
        input.parentElement.querySelector(".val").textContent = value.toFixed(2);
        if (input.dataset.kind === "exposure") {
          // Exposure here is a per-material colour multiplier against the
          // pristine colour captured at load, so the slider is always reversible.
          if (base.color && entry.material.color) {
            entry.material.color.copy(base.color).multiplyScalar(value);
          }
        } else {
          entry.material.roughness = value;
        }
        entry.material.needsUpdate = true;
      });
    }
    host.appendChild(row);
  }
}

/* - healing: a fixed copy, never the original */

const HEALABLE = /\.(png|tga|jpe?g|obj)$/i;

function resetHeal() {
  const button = $("asset-heal");
  const asset = state.asset;
  state.healPreview = null;
  button.hidden = !(asset && HEALABLE.test(asset.filename || "") && asset.kind !== "broken");
  button.disabled = false;
  button.textContent = "Check for fixes";
  $("heal-result").hidden = true;
  $("heal-result").innerHTML = "";
}

async function healSelected() {
  const asset = state.asset;
  if (!asset) return;
  const button = $("asset-heal");
  const result = $("heal-result");
  button.disabled = true;
  try {
    if (!state.healPreview || state.healPreview.asset_id !== asset.id) {
      const preview = await json(`/api/assets/${asset.id}/heal`);
      if (!state.asset || state.asset.id !== asset.id) return;
      state.healPreview = preview;
      result.hidden = false;
      if (preview.healable) {
        result.innerHTML = '<div><strong>The healer can fix this:</strong></div>'
          + `<ul>${preview.changes.map((line) => `<li>${escapeHtml(line)}</li>`).join("")}</ul>`
          + `<div class="sub">Checked against ${escapeHtml(preview.budget)}. The fixed copy `
          + "becomes the next version of this asset; this version is not changed.</div>";
        button.textContent = "Make fixed copy";
        button.disabled = false;
      } else {
        result.innerHTML = `<div><strong>Nothing to fix here:</strong> ${escapeHtml(preview.reason)}.</div>`;
        button.hidden = true;
      }
      return;
    }
    button.textContent = "Fixing…";
    const made = await json(`/api/assets/${asset.id}/heal`, { method: "POST" });
    await refreshAssets();
    await selectAsset(made.copy_id);
    $("status").textContent = `fixed copy of ${asset.filename}: ${made.asset.filename}`;
  } catch (error) {
    result.hidden = false;
    result.innerHTML = `<div class="error">Could not fix it: ${escapeHtml(error.message)}</div>`;
    button.disabled = false;
    button.textContent = "Check for fixes";
    state.healPreview = null;
  }
}

$("asset-heal").addEventListener("click", () => { healSelected(); });

function refreshCollisionExport() {
  resetHeal();
  const link = $("collision-export");
  const token = state.token ? `?token=${encodeURIComponent(state.token)}` : "";
  for (const [id, path] of [["asset-report", "report"], ["asset-download", "file"]]) {
    const anchor = $(id);
    anchor.hidden = !state.asset;
    if (state.asset) anchor.href = `/api/assets/${state.asset.id}/${path}${token}`;
  }
  if (!state.asset) {
    link.style.display = "none";
    return;
  }
  link.style.display = "";
  link.href = `/api/assets/${state.asset.id}/collision.obj`
    + (state.token ? `?token=${encodeURIComponent(state.token)}` : "");
}

function renderNotes() {
  const container = $("note-list");
  const notes = (state.asset && state.asset.notes) || [];
  renderPins();
  if (!notes.length) {
    container.innerHTML = '<div class="empty">No notes yet.</div>';
    return;
  }
  container.innerHTML = "";
  const token = state.token ? `?token=${encodeURIComponent(state.token)}` : "";
  notes.forEach((note) => {
    const element = document.createElement("div");
    element.className = "note" + (state.activeNote === note.id ? " active" : "");
    element.dataset.noteId = note.id;
    const badge = note.pin ? `<span class="pin-badge">#${note.pin.number}</span>` : "";
    element.innerHTML =
      `<div class="head"><span>${badge}<span class="cat">${escapeHtml(note.category)}</span></span>`
      + `<span>${escapeHtml(note.author || "anonymous")}</span></div>`
      + `<div class="body">${renderMarkdown(note.note_text)}</div>`
      + (note.screenshot ? `<img class="shot" alt="the view this note was pinned in" `
         + `src="${note.screenshot}${token}" title="Show this view">` : "")
      + noteStatusHtml(note)
      + `<div class="head" style="margin-top:6px"><span>`
      + `${escapeHtml(note.created_at.replace("T", " "))}</span><span class="note-actions">`
      + (note.pin ? `<button class="chip" data-view style="padding:2px 8px">view</button>`
         + `<button class="chip" data-link style="padding:2px 8px" title="Copy a link that opens this view">link</button>` : "")
      + `<button class="chip" data-note="${note.id}" style="padding:2px 8px">`
      + `delete</button></span></div>`;
    for (const button of element.querySelectorAll("[data-note-action]")) {
      button.addEventListener("click", () => moveNote(note, button.dataset.noteAction));
    }
    element.querySelector("[data-note]").addEventListener("click", async () => {
      try {
        await api(`/api/notes/${note.id}`, { method: "DELETE" });
        await refreshSelected();
      } catch (error) { $("status").textContent = `error: ${error.message}`; }
    });
    if (note.pin) {
      element.querySelector("[data-view]").addEventListener("click", () => showNoteView(note));
      const shot = element.querySelector(".shot");
      if (shot) shot.addEventListener("click", () => showNoteView(note));
      element.querySelector("[data-link]").addEventListener("click", async () => {
        const link = `${window.location.origin}/viewer?asset=${state.asset.id}&note=${note.id}`;
        try {
          await navigator.clipboard.writeText(link);
          $("status").textContent = "link to this view copied";
        } catch (error) { $("status").textContent = link; }
      });
    }
    container.appendChild(element);
  });
}

/* - note status (17 Nov 2026): Open -> Fixed (the artist) -> Accepted (a
 * reviewer), or Reopened. Each step is kept with who and when. */

const NOTE_STATUS_WORDS = { open: "Open", fixed: "Fixed", accepted: "Accepted" };
const NOTE_ACTION_WORDS = { fixed: "marked fixed", accepted: "accepted", reopened: "reopened" };

function noteStatusHtml(note) {
  const status = note.status || "open";
  const last = (note.events || []).slice(-1)[0];
  const by = last ? ` · ${escapeHtml(NOTE_ACTION_WORDS[last.action] || last.action)} by `
    + `${escapeHtml(last.who)}${last.verified ? "" : " (name typed)"}, `
    + `${escapeHtml(shortTime(last.created_at))}` : "";
  const buttons = [];
  if (status === "open" && can("note")) buttons.push(["fixed", "Mark fixed"]);
  if (status !== "accepted" && can("review")) buttons.push(["accepted", "Accept"]);
  if (status !== "open" && can("review")) buttons.push(["reopened", "Reopen"]);
  const history = (note.events || []).length > 1
    ? `<details class="note-history"><summary>${note.events.length} steps</summary>`
      + note.events.map((event) => `<div>${escapeHtml(shortTime(event.created_at))} · `
        + `${escapeHtml(NOTE_ACTION_WORDS[event.action] || event.action)} by ${escapeHtml(event.who)}`
        + (event.comment ? `: ${escapeHtml(event.comment)}` : "") + "</div>").join("")
      + "</details>" : "";
  return `<div class="note-status"><span class="note-state ${escapeHtml(status)}">`
    + `${escapeHtml(NOTE_STATUS_WORDS[status] || status)}</span>${by}`
    + (last && last.comment ? `<div class="note-comment">${escapeHtml(last.comment)}</div>` : "")
    + (buttons.length ? `<div class="note-status-actions">${buttons.map(([action, label]) =>
      `<button class="chip" data-note-action="${action}">${label}</button>`).join("")}</div>` : "")
    + history + "</div>";
}

async function moveNote(note, action) {
  const body = { action };
  if (!(state.me && state.me.signed_in)) {
    body.who = $("note-author").value.trim() || $("review-name").value.trim();
    if (!body.who) {
      $("status").textContent = "type your name (beside Add note) first";
      $("note-author").focus();
      return;
    }
  }
  if (action !== "accepted") {
    const comment = window.prompt(action === "fixed" ? "What did you change? (optional)"
      : "Why is it reopened? (optional)", "");
    if (comment === null) return;
    body.comment = comment;
  }
  try {
    await json(`/api/notes/${note.id}/status`, {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
    });
    await refreshSelected();
    $("status").textContent = `note ${note.pin ? `#${note.pin.number} ` : ""}${NOTE_ACTION_WORDS[action]}`;
  } catch (error) {
    $("status").textContent = `could not change the note: ${error.message}`;
  }
}

/* - pinned notes (W5): a point on the model, the camera it was seen from, and
 * a picture of that view. Pins are numbered oldest first by the server. */

const raycaster = new THREE.Raycaster();
const pointerDown = { x: 0, y: 0 };

function setPinning(on) {
  state.pinning = !!on;
  host.classList.toggle("pinning", state.pinning);
  $("note-pin").classList.toggle("active", state.pinning);
  $("note-pin-state").textContent = state.pinning ? "click the model where the note is about"
    : (state.pinDraft ? "pinned here - write the note, then Add note" : "");
}

function pinsShown() {
  const notes = (state.asset && state.asset.notes) || [];
  return state.sceneObjects.model ? notes.filter((note) => note.pin) : [];
}

function renderPins() {
  const layer = $("pins");
  if (!layer) return;
  layer.innerHTML = "";
  pinsShown().forEach((note) => {
    const marker = document.createElement("div");
    marker.className = "pin-marker" + (state.activeNote === note.id ? " active" : "");
    marker.textContent = note.pin.number;
    marker.title = `#${note.pin.number} ${note.category}: ${note.note_text.slice(0, 80)}`;
    marker.dataset.noteId = note.id;
    marker.addEventListener("click", () => showNoteView(note));
    layer.appendChild(marker);
  });
  if (state.pinDraft) {
    const draft = document.createElement("div");
    draft.className = "pin-marker draft";
    draft.textContent = "+";
    draft.dataset.draft = "1";
    layer.appendChild(draft);
  }
  placePins();
}

const projected = new THREE.Vector3();
function placePins() {
  const layer = $("pins");
  if (!layer || !layer.children.length) return;
  const width = host.clientWidth;
  const height = host.clientHeight;
  const byId = new Map(pinsShown().map((note) => [String(note.id), note.pin.point]));
  Array.from(layer.children).forEach((marker) => {
    const point = marker.dataset.draft ? state.pinDraft && state.pinDraft.point
      : byId.get(marker.dataset.noteId);
    if (!point) { marker.hidden = true; return; }
    projected.set(point[0], point[1], point[2]).project(camera);
    const visible = projected.z > -1 && projected.z < 1
      && Math.abs(projected.x) <= 1.05 && Math.abs(projected.y) <= 1.05;
    marker.hidden = !visible;
    if (visible) {
      marker.style.left = `${(projected.x + 1) / 2 * width}px`;
      marker.style.top = `${(1 - projected.y) / 2 * height}px`;
    }
  });
}

function flyTo(view, duration = 600) {
  const position = new THREE.Vector3(...view.position);
  const target = new THREE.Vector3(...view.target);
  if (view.fov && Math.abs(view.fov - camera.fov) > 0.01) {
    camera.fov = view.fov;
    camera.updateProjectionMatrix();
  }
  state.flight = { from: camera.position.clone(), fromTarget: controls.target.clone(),
                   position, target, start: performance.now(), duration };
}

function stepFlight() {
  const flight = state.flight;
  if (!flight) return;
  const t = Math.min(1, (performance.now() - flight.start) / flight.duration);
  const eased = t < 0.5 ? 2 * t * t : 1 - Math.pow(-2 * t + 2, 2) / 2;
  camera.position.lerpVectors(flight.from, flight.position, eased);
  controls.target.lerpVectors(flight.fromTarget, flight.target, eased);
  if (t >= 1) state.flight = null;
}

async function showNoteView(note) {
  if (!note || !note.pin) return;
  state.activeNote = note.id;
  const level = note.pin.level || "source";
  if (level !== state.level && state.asset) {
    const button = Array.from($("lod-buttons").children)
      .find((child) => child.dataset.level === level);
    if (button) {
      // Wait for that level to be on screen: loading it frames the camera,
      // which would otherwise undo the flight.
      const before = state.sceneObjects.model;
      button.click();
      await waitForModel(15000, before);
    }
  }
  flyTo(note.pin.camera);
  renderNotes();
  const element = $("note-list").querySelector(`[data-note-id="${note.id}"]`);
  if (element) element.scrollIntoView({ block: "nearest", behavior: "smooth" });
  $("status").textContent = `note #${note.pin.number}: ${note.category}`;
}

/* The view as a small JPEG: rendered now (the canvas is cleared after each
 * frame), scaled to 800 px wide at most. HTML pins are not in the picture. */
function captureView() {
  renderer.render(scene, camera);
  const source = renderer.domElement;
  const scale = Math.min(1, 800 / Math.max(1, source.width));
  const canvas = document.createElement("canvas");
  canvas.width = Math.max(1, Math.round(source.width * scale));
  canvas.height = Math.max(1, Math.round(source.height * scale));
  canvas.getContext("2d").drawImage(source, 0, 0, canvas.width, canvas.height);
  return canvas.toDataURL("image/jpeg", 0.85);
}

$("note-pin").addEventListener("click", () => {
  if (!state.sceneObjects.model) return;
  if (state.pinDraft || state.pinning) {
    state.pinDraft = null;
    setPinning(false);
    renderPins();
    return;
  }
  setPinning(true);
});

renderer.domElement.addEventListener("pointerdown", (event) => {
  pointerDown.x = event.clientX;
  pointerDown.y = event.clientY;
});

renderer.domElement.addEventListener("pointerup", (event) => {
  // A click, not the end of an orbit drag.
  if (!state.pinning || !state.sceneObjects.model) return;
  if (Math.hypot(event.clientX - pointerDown.x, event.clientY - pointerDown.y) > 4) return;
  const rect = renderer.domElement.getBoundingClientRect();
  const ndc = new THREE.Vector2(((event.clientX - rect.left) / rect.width) * 2 - 1,
                                -((event.clientY - rect.top) / rect.height) * 2 + 1);
  raycaster.setFromCamera(ndc, camera);
  const hit = raycaster.intersectObject(state.sceneObjects.model, true)
    .find((item) => item.object.isMesh && item.object.visible);
  if (!hit) {
    $("note-pin-state").textContent = "that missed the model - click on it";
    return;
  }
  const normal = hit.face ? hit.face.normal.clone().transformDirection(hit.object.matrixWorld) : null;
  state.pinDraft = { point: hit.point.toArray(), normal: normal ? normal.toArray() : null };
  setPinning(false);
  renderPins();
  $("note-text").focus();
});

/* - upload */

/* A different file with a name already in the library: ask, never merge
 * silently - two unrelated rock.obj files used to become v1 and v2 of one
 * asset, and one of them vanished from the library (audit 2026-11-02). */
function askVersionChoice(name, existing) {
  const box = $("version-choice");
  $("version-choice-text").textContent =
    `${name} is already in the library (v${existing.version}). Is this file its next version, `
    + "or a different asset with the same name?";
  box.hidden = false;
  return new Promise((resolve) => {
    const done = (answer) => {
      box.hidden = true;
      ["vc-version", "vc-new", "vc-cancel"].forEach((id) => { $(id).onclick = null; });
      resolve(answer);
    };
    $("vc-version").onclick = () => done("version");
    $("vc-new").onclick = () => done("new");
    $("vc-cancel").onclick = () => done("cancel");
  });
}

async function uploadFile(file, choice = null) {
  checkUploadSize(file);
  const params = {
    filename: file.name,
    uploader: $("note-author").value.trim() || "anonymous",
  };
  if (choice && choice.version_of) params.version_of = String(choice.version_of);
  else if (choice && choice.new_asset) params.new_asset = "1";
  else params.ask = "1";
  const query = new URLSearchParams(params);
  try {
    const response = await api(`/api/assets?${query}`, {
      method: "POST",
      headers: { "Content-Type": "application/octet-stream" },
      body: file,
    });
    return response.json();
  } catch (error) {
    const body = error.body || {};
    if (!choice && error.status === 409 && body.choice === "version_or_new" && body.existing) {
      const answer = await askVersionChoice(file.name, body.existing);
      if (answer === "cancel") throw new Error("upload cancelled");
      return uploadFile(file, answer === "version" ? { version_of: body.existing.id }
                                                   : { new_asset: true });
    }
    throw error;
  }
}

async function uploadSidecar(assetId, file, written) {
  checkUploadSize(file);
  const query = new URLSearchParams({ filename: written || file.name });
  const response = await api(`/api/assets/${assetId}/files?${query}`, {
    method: "POST",
    headers: { "Content-Type": "application/octet-stream" },
    body: file,
  });
  return response.json();
}

// Upload order for a multi-file drop: the files that are assets in their own
// right first, then the .mtl they name, then everything else. Windows hands a
// drop over alphabetically, so "crate.mtl" used to go up before "crate.obj"
// and became an asset of its own - and took the texture with it (the developer's
// 4 Nov test: the crates, the boulder and its shippable LOD lost their
// textures, and approving the .obj could not cover its .mtl at submit).
const UPLOAD_RANK = { ".gltf": 0, ".obj": 0, ".fbx": 0, ".glb": 0, ".mtl": 1 };
const uploadRank = (name) => (suffixOf(name) in UPLOAD_RANK ? UPLOAD_RANK[suffixOf(name)] : 2);
const baseName = (uri) => String(uri || "").split(/[\\/]/).pop().toLowerCase();

/* Upload one or more files, one after another, and say what happened to each.
 * Files an asset references (rock.bin, crate.mtl, wood_Albedo.png) go into that
 * asset's folder instead of becoming assets of their own - dropped together
 * with it, or dropped later onto the selected asset that is waiting for them.
 * A refused file (an .exe, an oversized export) is reported, not swallowed. */
async function uploadFiles(files) {
  const pending = Array.from(files || []);
  if (!pending.length) return;
  setStatus("uploading…");                 // clears a red refusal from the last drop
  const done = [];
  const refused = [];
  let attached = 0;
  const lodsAdded = [];
  let lodTarget = null;
  const total = pending.length;
  // Every file in this drop, by name. A file an asset takes as a sidecar stays
  // available to the next asset too (two crates sharing one checker texture),
  // and is only uploaded as an asset of its own if nothing took it.
  const dropped = new Map(pending.map((file) => [file.name.toLowerCase(), file]));
  const taken = new Set();
  const take = (name) => {
    const file = dropped.get(name) || null;
    if (file) taken.add(file);
    return file;
  };
  const attachMissing = async (asset) => {
    // Repeat: an .mtl that arrives names textures of its own.
    const sent = new Set();
    for (let round = 0; round < 4 && asset; round += 1) {
      // Missing files, and files carried from the version before: a newer copy
      // dropped with the model replaces the carried one.
      const wanted = [...(asset.missing || []), ...(asset.carried || [])]
        .filter((uri) => !sent.has(uri))
        .map((uri) => [uri, take(baseName(uri))])
        .filter(([, file]) => file);
      if (!wanted.length) break;
      for (const [uri, file] of wanted) {
        sent.add(uri);
        $("status").textContent = `adding ${file.name} to ${asset.filename}`;
        try {
          asset = await uploadSidecar(asset.id, file, uri.includes(":") ? file.name : uri);
          attached += 1;
        } catch (error) {
          refused.push(refusal(file, error));
        }
      }
    }
    return asset;
  };

  // 1. Files that are waiting on the selected asset.
  if (state.asset && ((state.asset.missing || []).length || (state.asset.carried || []).length)) {
    state.asset = await attachMissing(state.asset) || state.asset;
  }
  // 2. "rock_LOD1.fbx" is LOD1 of the asset named rock.* - the selected one if
  //    it matches, else the newest match in the library.
  for (const file of pending.slice()) {
    const match = file.name.match(/^(.*)_lod([1-4])\.(glb|gltf|obj|fbx)$/i);
    if (!match) continue;
    const stem = match[1].toLowerCase();
    const sameStem = (asset) => asset && asset.kind === "mesh"
      && asset.filename.toLowerCase().replace(/\.[^.]+$/, "") === stem;
    const target = sameStem(state.asset) ? state.asset : (state.assets || []).find(sameStem);
    if (!target) continue;
    pending.splice(pending.indexOf(file), 1);
    taken.add(file);
    $("status").textContent = `adding ${file.name} as LOD${match[2]} of ${target.filename}`;
    try {
      await uploadLodFile(file, `LOD${match[2]}`, target);
      lodsAdded.push(`${file.name} -> LOD${match[2]} of ${target.filename}`);
      lodTarget = target.id;
    } catch (error) {
      refused.push(refusal(file, error));
    }
  }
  // 3. Meshes first, then .mtl, then the rest, so sidecars find their asset.
  //    (Array.sort is stable: within a rank the drop order is kept.)
  pending.sort((a, b) => uploadRank(a.name) - uploadRank(b.name));
  while (pending.length) {
    const file = pending.shift();
    if (taken.has(file)) continue;          // already went in as a sidecar
    $("status").textContent = total > 1
      ? `uploading ${total - pending.length}/${total}: ${file.name}` : `uploading ${file.name}`;
    try {
      done.push(await attachMissing(await uploadFile(file)));
    } catch (error) {
      refused.push(refusal(file, error));
    }
  }
  await refreshAssets().catch(() => {});
  if (done.length) await selectAsset(done[done.length - 1].id);
  else if (lodTarget !== null) await selectAsset(lodTarget);
  else if (attached && state.asset) await selectAsset(state.asset.id);
  const parts = [];
  if (done.length === 1) {
    const asset = done[0];
    parts.push(asset.unchanged
      ? `${asset.filename} is unchanged - the same file as v${asset.version}, nothing added`
      : `${asset.filename} uploaded${asset.version > 1 ? ` as v${asset.version}` : ""}`
        + (asset.kind === "mesh" ? ` (${fmt(asset.triangle_count)} tris)` : ""));
  } else if (done.length) {
    parts.push(`${done.length} files uploaded`);
  }
  if (attached) parts.push(`${attached} file${attached === 1 ? "" : "s"} added alongside`);
  if (lodsAdded.length) parts.push(`LOD added: ${lodsAdded.join("; ")}`);
  if (refused.length) parts.push(`refused: ${refused.join("; ")}`);
  setStatus(parts.join(" - "), refused.length > 0);
}

/* - wiring */

for (const button of document.querySelectorAll("[data-texture-mode]")) {
  button.addEventListener("click", () => setTextureMode(button.dataset.textureMode));
}
for (const button of document.querySelectorAll("[data-sphere-repeat]")) {
  button.addEventListener("click", () => setSphereRepeat(Number(button.dataset.sphereRepeat)));
}
$("sphere-back").addEventListener("click", () => leaveSphere());
$("lod-generate").addEventListener("click", () => { generateLods(); });
$("bake-run").addEventListener("click", () => { bakePolypaint(); });
$("lod-cancel").addEventListener("click", () => { cancelLodJob(); });
$("detail-toggle").addEventListener("click", async () => {
  if (!state.asset) return;
  if (state.showingLight) {
    $("full-detail").click();
    return;
  }
  const id = state.asset.id;
  state.fullDetail.delete(id);
  $("status").textContent = `loading the lighter preview of ${state.asset.filename}`;
  try {
    await loadModel(id, "source", true);
    if (state.asset && state.asset.id === id) $("status").textContent = state.asset.filename;
  } catch (error) {
    if (state.asset && state.asset.id === id) {
      showPreviewWarning(`The lighter preview could not be displayed: ${error.message}`, "error");
    }
  }
});
$("full-detail").addEventListener("click", async () => {
  if (!state.asset) return;
  const id = state.asset.id;
  state.fullDetail.add(id);
  $("full-detail").hidden = true;
  $("status").textContent = `loading the full ${state.asset.filename}`;
  try {
    await loadModel(id, "source");
    if (state.asset && state.asset.id === id) $("status").textContent = state.asset.filename;
  } catch (error) {
    if (state.asset && state.asset.id === id) {
      showPreviewWarning(`The full model could not be displayed: ${error.message}`, "error");
      $("status").textContent = `${state.asset.filename}: could not display it`;
    }
  }
});
$("bake-preset").addEventListener("change", applyBakePreset);
$("bake-pak").addEventListener("change", applyBakePreset);
$("asset-delete").addEventListener("click", () => { deleteSelected(); });
$("lod-upload").addEventListener("change", async (event) => {
  const file = event.target.files && event.target.files[0];
  event.target.value = "";
  if (!file || !state.asset) return;
  const level = $("lod-upload-level").value;
  $("lod-progress").textContent = `uploading ${file.name} as ${level}`;
  try {
    await uploadLodFile(file, level);
    await refreshSelected();
    const lod = (state.asset.lods || []).find((item) => item.level === level);
    $("lod-progress").textContent = `${file.name} is now ${level}`
      + (lod && lod.warning ? ` - warning: ${lod.warning}` : "");
  } catch (error) {
    $("lod-progress").textContent = `error: ${error.message}`;
  }
});

$("upload").addEventListener("change", (event) => {
  const files = Array.from(event.target.files || []);
  event.target.value = "";
  uploadFiles(files);
});

["dragenter", "dragover"].forEach((name) =>
  host.addEventListener(name, (event) => {
    event.preventDefault();
    $("dropzone").classList.add("visible");
  }));
["dragleave", "drop"].forEach((name) =>
  host.addEventListener(name, (event) => {
    event.preventDefault();
    $("dropzone").classList.remove("visible");
  }));
host.addEventListener("drop", (event) => {
  uploadFiles(event.dataTransfer.files);
});

$("mode-textured").addEventListener("click", () => setViewMode("textured"));
$("mode-geometry").addEventListener("click", () => setViewMode("geometry"));
$("mode-uv").addEventListener("click", () => setViewMode("uv"));
$("mode-texel").addEventListener("click", () => setViewMode("texel"));
$("normals").addEventListener("click", () => {
  state.normals = !state.normals;
  $("normals").classList.toggle("active", state.normals);
  drawNormals();
});
$("scale").addEventListener("click", () => {
  state.scale = !state.scale;
  $("scale").classList.toggle("active", state.scale);
  drawScale();
  updateReadout();
});
$("wireframe").addEventListener("click", () => {
  state.wireframe = !state.wireframe;
  $("wireframe").classList.toggle("active", state.wireframe);
  applyWireframe();
});
$("collision").addEventListener("click", async () => {
  state.collision = !state.collision;
  $("collision").classList.toggle("active", state.collision);
  await refreshCollisionOverlay();
});
$("brightness").addEventListener("input", (event) => {
  const value = Number(event.target.value);
  renderer.toneMappingExposure = value;
  key.intensity = 2.4 * value;
  rim.intensity = 1.2 * value;
  $("brightness-out").textContent = value.toFixed(2);
});

$("collision-derive").addEventListener("click", async () => {
  if (!state.asset) return;
  const kind = $("collision-kind").value;
  try {
    let data;
    const model = state.sceneObjects.model;
    if (!model) return;
    model.updateMatrixWorld(true);
    if (kind === "box") {
      const box = boxOf(model);
      data = { min: box.min.toArray(), max: box.max.toArray() };
    } else if (kind === "sphere") {
      // The bounding sphere of the box - half its diagonal - so the proxy
      // contains the mesh. Half the largest side left a cube's corners outside.
      const sphere = boxOf(model).getBoundingSphere(new THREE.Sphere());
      data = { center: sphere.center.toArray(), radius: sphere.radius };
    } else {
      // Send the points that reach furthest in 64 directions, in world space.
      // Sampling every Nth vertex missed the extremes, ignored node transforms,
      // and sent up to 4,000 points that export then refused.
      const directions = [];
      const golden = Math.PI * (3 - Math.sqrt(5));
      for (let n = 0; n < 64; n += 1) {
        const y = 1 - 2 * (n + 0.5) / 64;
        const r = Math.sqrt(Math.max(0, 1 - y * y));
        directions.push(new THREE.Vector3(Math.cos(golden * n) * r, y, Math.sin(golden * n) * r));
      }
      const best = directions.map(() => ({ score: -Infinity, point: null }));
      const point = new THREE.Vector3();
      model.traverse((node) => {
        if (!node.isMesh || !node.geometry || !node.geometry.attributes.position) return;
        const position = node.geometry.attributes.position;
        for (let i = 0; i < position.count; i += 1) {
          point.fromBufferAttribute(position, i).applyMatrix4(node.matrixWorld);
          directions.forEach((direction, d) => {
            const score = point.dot(direction);
            if (score > best[d].score) best[d] = { score, point: point.toArray() };
          });
        }
      });
      data = { points: best.filter((item) => item.point).map((item) => item.point) };
    }
    await api(`/api/assets/${state.asset.id}/collision`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ kind, data }),
    });
    state.asset = await json(`/api/assets/${state.asset.id}`);
    await refreshCollisionOverlay();
  } catch (error) {
    $("status").textContent = `error: ${error.message}`;
  }
});

$("note-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  if (!state.asset) return;
  const text = $("note-text").value.trim();
  if (!text) return;
  try {
    const payload = {
      asset_id: state.asset.id,
      category: $("note-category").value,
      note_text: text,
      author: $("note-author").value.trim() || "anonymous",
    };
    if (state.pinDraft) {
      payload.pin = {
        point: state.pinDraft.point,
        camera: { position: camera.position.toArray(), target: controls.target.toArray(),
                  fov: camera.fov },
        level: state.level,
      };
      if (state.pinDraft.normal) payload.pin.normal = state.pinDraft.normal;
      payload.screenshot = captureView();
    }
    const note = await (await api("/api/notes", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    })).json();
    $("note-text").value = "";
    state.pinDraft = null;
    setPinning(false);
    if (note && note.pin) state.activeNote = note.id;
    await refreshSelected();
    refreshAssets().catch(() => {});     // the library's and header's note counts
  } catch (error) {
    $("status").textContent = `error: ${error.message}`;
  }
});

/* - live events */

function connectLive() {
  if (!window.EventSource) return;
  const query = state.token ? `?token=${encodeURIComponent(state.token)}` : "";
  const source = new EventSource(`/api/events${query}`);

  source.addEventListener("asset", () => {
    refreshAssets().catch(() => {});
  });
  source.addEventListener("asset-deleted", (event) => {
    const payload = JSON.parse(event.data);
    if (state.asset && state.asset.id === payload.asset_id) {
      clearSelection();
      $("status").textContent = "the asset you were viewing was deleted";
    }
    refreshAssets().catch(() => {});
  });
  for (const type of ["notes", "collision", "lod"]) {
    source.addEventListener(type, (event) => {
      const payload = JSON.parse(event.data || "{}");
      if (!state.asset || (payload.asset_id && payload.asset_id !== state.asset.id)) return;
      // Someone else changed what this tab is looking at: re-read, don't guess.
      const id = state.asset.id;
      json(`/api/assets/${id}`).then((asset) => {
        if (!state.asset || state.asset.id !== id) return;
        const keepLevel = state.level;
        state.asset = asset;
        renderNotes();
        showVerdict(asset);
        refreshCollisionOverlay().catch(() => {});
        if (type === "lod") {
          state.level = asset.lods.some((lod) => lod.level === keepLevel) ? keepLevel : "source";
          buildLodButtons();
          renderLodList();
        }
      }).catch(() => {});
    });
  }
  source.onerror = () => {
    $("status").textContent = "live: reconnecting";
  };
}

/* - rules inspector */

/* Read-only card: what the gate would enforce for this project. It renders the
 * server's /api/rules payload and nothing else - no editing lives here, because
 * a budget that can be changed from a review screen is a budget nobody owns. */

const rules = { loaded: false, loading: false };

function textureCell(edge, powerOfTwo) {
  if (edge === null || edge === undefined) {
    return '<span class="na" title="not enforced by the gate">-</span>';
  }
  const label = `${fmt(edge)} - ${fmt(edge)}`;
  if (!powerOfTwo) return escapeHtml(label);
  return `<span title="power-of-two required">${escapeHtml(label)}</span>`;
}

/* A number the gate does not enforce is not zero, it is unknown: showing "-"
 * with an explanation beats inventing a limit an artist would optimise for. */
function numberCell(value, options = {}) {
  const { looser = false, title = "" } = options;
  if (value === null || value === undefined || value === "") {
    return '<span class="na" title="not enforced by the gate">-</span>';
  }
  const className = looser ? ' class="loose"' : "";
  const hint = title ? ` title="${escapeHtml(title)}"` : "";
  return `<span${className}${hint}>${fmt(value)}</span>`;
}

function renderRulesRow(label, kind, budget, baseline, isDefault) {
  const looser = (value, base) => !isDefault && base !== null && base !== undefined
                                && value !== null && value !== undefined && value > base;
  const triangleIsLoose = looser(budget.max_triangles, baseline.max_triangles);
  const cells = [
    `<td class="cat">${escapeHtml(label)}${kind ? `<span class="kind">${escapeHtml(kind)}</span>` : ""}</td>`,
    `<td class="num">${numberCell(budget.max_triangles, {
      looser: triangleIsLoose,
      title: triangleIsLoose ? "triangle budget is looser than the project default" : "",
    })}</td>`,
    `<td class="num">${numberCell(budget.max_vertices)}</td>`,
    `<td class="num">${textureCell(budget.max_texture_edge, budget.power_of_two)}</td>`,
    `<td class="num">${numberCell(budget.max_material_slots)}</td>`,
  ];
  return `<tr class="${isDefault ? "is-default" : ""}">${cells.join("")}</tr>`;
}

function renderRules(data) {
  const meta = $("rules-meta");
  const host = $("rules-table");
  const budget = data.global_budget;

  if (!budget) {
    const message = data.error || "no budget available";
    meta.innerHTML = `<span class="badge bad">rules unavailable</span>`
      + `<span class="badge">${escapeHtml(data.source || "unknown source")}</span>`;
    host.innerHTML = `<div class="rules-note">${escapeHtml(message)}</div>`;
    return;
  }

  const tags = Array.isArray(data.tag_budgets) ? data.tag_budgets : [];
  const platform = data.target_platform && data.target_platform !== "default"
    ? `<span class="badge"><strong>platform</strong> ${escapeHtml(data.target_platform)}</span>`
    : `<span class="badge" title="no [platforms.&lt;name&gt;] profile applied">`
      + `<strong>platform</strong> default</span>`;
  const tagMode = `<span class="badge${data.tag_mode === "strict" ? " warn" : ""}"`
    + ` title="how a folder name is matched to a tag">`
    + `<strong>tags</strong> ${escapeHtml(data.tag_mode || "suggest")}</span>`;
  const pot = budget.power_of_two
    ? `<span class="badge"><strong>textures</strong> power-of-two</span>`
    : `<span class="badge warn"><strong>textures</strong> any size</span>`;
  const degenerate = budget.allow_degenerate
    ? `<span class="badge warn"><strong>degenerate</strong> allowed</span>`
    : `<span class="badge"><strong>degenerate</strong> checked</span>`;

  meta.innerHTML = [platform, tagMode, pot, degenerate].join("");

  host.innerHTML = `
    <table class="rules-table">
      <thead>
        <tr>
          <th>Category / tag</th>
          <th class="num">Triangles</th>
          <th class="num">Vertices</th>
          <th class="num">Texture</th>
          <th class="num">Slots</th>
        </tr>
      </thead>
      <tbody>
        ${renderRulesRow("Project default", "global budget", budget, budget, true)}
        ${tags.map((tag) => renderRulesRow(tag.tag, "tag", tag, budget, false)).join("")}
      </tbody>
    </table>
    ${tags.length ? "" : `<div class="rules-note">No <code>[tags.*]</code> tables in this rules file -`
      + ` every asset is measured against the project default.</div>`}
    <div class="rules-note">
      Read-only. Change these in <code>rules.toml</code> (or the AssetHealth budget planner),
      then press -.
      ${budget.max_vertices === null || budget.max_vertices === undefined
        ? "Vertex caps are not enforced by the gate, so they show as -."
        : ""}
    </div>
    <div class="rules-source">${escapeHtml(data.source || "")}</div>`;

  // The status bar names the asset on screen; the rules never overwrite that.
  if (!state.asset) {
    $("status").textContent = tags.length
      ? `${tags.length} tag budget${tags.length === 1 ? "" : "s"} loaded`
      : "rules loaded";
  }
}

async function loadRules(force = false) {
  if (rules.loading || (rules.loaded && !force)) return;
  rules.loading = true;
  if (force || !rules.loaded) {
    $("rules-meta").innerHTML = '<div class="empty">Loading rules</div>';
  }
  try {
    renderRules(await json("/api/rules"));
    rules.loaded = true;
  } catch (error) {
    $("rules-meta").innerHTML =
      `<span class="badge bad">cannot load rules</span>`;
    $("rules-table").innerHTML =
      `<div class="rules-note">${escapeHtml(error.message)}</div>`;
  } finally {
    rules.loading = false;
  }
}

function setTab(name) {
  for (const tab of document.querySelectorAll(".tab")) {
    const active = tab.dataset.tab === name;
    tab.classList.toggle("is-active", active);
    tab.setAttribute("aria-selected", active ? "true" : "false");
  }
  $("pane-assets").classList.toggle("is-hidden", name !== "assets");
  $("pane-rules").classList.toggle("is-hidden", name !== "rules");
  document.body.classList.toggle("rules-open", name === "rules");
  if (window.location.hash !== `#${name}`) {
    window.history.replaceState(null, "", `#${name}`);
  }
  if (name === "rules") loadRules();
}

for (const tab of document.querySelectorAll(".tab")) {
  tab.addEventListener("click", () => setTab(tab.dataset.tab));
}
$("rules-refresh").addEventListener("click", () => loadRules(true));

/* `#rules` opens the tab directly, so a lead can paste a link that lands on the
 * budgets instead of the asset list. `?tab=rules` does the same and survives the
 * tools that strip a fragment (headless capture, some chat clients). */
/* - gate verdicts, carried over from AssetHealth */
state.filter = state.filter || "all";

function applyVerdictFilter() {
  const wanted = state.filter;
  for (const row of $("asset-list").querySelectorAll(".asset")) {
    const verdict = row.dataset.verdict || "";
    const review = row.dataset.review || "";
    const texture = row.dataset.kind === "texture";
    row.hidden = !(wanted === "textures" ? texture
      : wanted === "attention" ? verdict === "failed"
        : !texture && (wanted === "all"
          || (wanted === "passed" && verdict === "passed")
          || (wanted === "to-review" && (review === "" || review === "in_review"))
          || (wanted === "approved" && review === "approved")));
  }
  // Say why the list is empty, where it is.
  const list = $("asset-list");
  let note = list.querySelector(".empty.filtered");
  const rows = [...list.querySelectorAll(".asset")];
  const shown = rows.some((row) => !row.hidden);
  if (rows.length && !shown) {
    if (!note) {
      note = document.createElement("div");
      note.className = "empty filtered";
      list.appendChild(note);
    }
    const anyTexture = rows.some((row) => row.dataset.kind === "texture");
    note.innerHTML = wanted === "textures"
      ? "No textures uploaded on their own.<br>A texture a model names is kept with that model."
      : wanted === "all" && anyTexture ? "No models yet.<br>The textures are under the Textures tab."
        : "Nothing here.";
  } else if (note) {
    note.remove();
  }
}

for (const button of document.querySelectorAll("button.filter")) {
  button.addEventListener("click", () => {
    for (const other of document.querySelectorAll("button.filter")) {
      other.classList.toggle("is-active", other === button);
    }
    state.filter = button.dataset.filter || "all";
    applyVerdictFilter();
  });
}
// Rows are re-rendered after every upload, so re-apply rather than wiring each one.
new MutationObserver(applyVerdictFilter).observe($("asset-list"), { childList: true });

function showVerdict(assetOrId) {
  // Called with the selected asset by selectAsset - so uploads, live updates
  // and ?asset= links show it too, not only a click on a library card.
  const body = $("verdict-body");
  const asset = assetOrId && typeof assetOrId === "object" ? assetOrId
    : (state.assets || []).find((item) => String(item.id) === String(assetOrId));
  if (!asset) {
    body.innerHTML = '<div class="empty">No asset selected.</div>';
    return;
  }
  // The verdict it arrived with (AssetHealth, a hook, the uploader), if any...
  let sent = "";
  if (verdictOf(asset)) {
    const problems = String(asset.verdict_problems || "").split("\n").filter(Boolean);
    sent =
      `<div class="verdict-sent"><div class="verdict-label">Sent with it</div>`
      + `<div class="verdict-line ${escapeHtml(verdictOf(asset))}">`
      + `${escapeHtml(verdictOf(asset).toUpperCase())}</div>`
      + (problems.length
        ? `<ul class="verdict-problems">${problems.map((line) => `<li>${escapeHtml(line)}</li>`).join("")}</ul>`
        : '<div class="sub">No rule was broken.</div>')
      + (asset.verdict_tags ? `<div class="verdict-tags">Category: ${escapeHtml(asset.verdict_tags)}</div>` : "")
      + (asset.source ? `<div class="verdict-source">sent from ${escapeHtml(asset.source)}</div>` : "")
      + "</div>";
  }
  body.innerHTML = sent
    + '<div id="verdict-check" class="verdict-check"><div class="sub">Checking it against the '
    + "project's rules…</div></div>"
    + (asset.healed_from
      ? `<div class="verdict-healed">Fixed copy of <a href="?asset=${encodeURIComponent(asset.healed_from)}" `
        + `data-asset="${escapeHtml(asset.healed_from)}">#${escapeHtml(asset.healed_from)}</a>, `
        + `verified by the gate: ${escapeHtml(asset.heal_notes || "")}</div>` : "")
    + ((asset.carried || []).length
      ? `<div class="verdict-carried">Carried from v${escapeHtml(asset.carried_from || "?")}`
        + ` (not sent with this version): ${(asset.carried || []).map(escapeHtml).join(", ")}.`
        + " Drop a newer file with the same name on this asset to replace it.</div>" : "")
    + (asset.provenance_auth === "open"
      ? '<div class="verdict-trust">Not authenticated: this workstation was open to the network '
        + "with no token when it arrived, so anyone could have sent it.</div>" : "");
  loadCheck(asset);
}

// ...and the gate run here, with the project's rules: the only place the notes
// (warnings) show - a normal map whose green points the wrong way, a packed
// mask never packed, an animated GIF - since a verdict is sent with its
// failures only. Each texture that came with a mesh is checked too.
let checkTicket = 0;

function noteList(lines, cls) {
  return lines.length
    ? `<ul class="${cls}">${lines.map((line) => `<li>${escapeHtml(line)}</li>`).join("")}</ul>` : "";
}

async function loadCheck(asset) {
  const ticket = ++checkTicket;
  let result;
  try {
    result = await json(`/api/assets/${asset.id}/check`);
  } catch (error) {
    if (ticket !== checkTicket) return;
    const box = $("verdict-check");
    if (box) box.innerHTML = `<div class="sub">Not checked here: ${escapeHtml(error.message)}</div>`;
    return;
  }
  const box = $("verdict-check");
  if (ticket !== checkTicket || !box) return;     // another asset was picked meanwhile
  if (!result.checked) {
    box.innerHTML = `<div class="verdict-label">Checked here</div>`
      + `<div class="sub">Not checked: ${escapeHtml(result.reason || "unknown")}</div>`;
    return;
  }
  const status = String(result.status || "").toLowerCase();
  const files = result.files || [];
  const said = files.filter((file) => (file.problems || []).length || (file.warnings || []).length);
  const quiet = files.length - said.length;
  box.innerHTML =
    `<div class="verdict-label" title="${escapeHtml(result.budget)}">Checked here against `
    + `${escapeHtml(String(result.budget || "").split(" (")[0])}</div>`
    + `<div class="verdict-line ${escapeHtml(status)}">${escapeHtml(String(result.status || ""))}`
    + `${result.metric ? ` <span class="sub">${escapeHtml(result.metric)}</span>` : ""}</div>`
    + noteList(result.problems || [], "verdict-problems")
    + ((result.warnings || []).length
      ? '<div class="verdict-notes-title">Notes</div>' + noteList(result.warnings, "verdict-notes") : "")
    + (!(result.problems || []).length && !(result.warnings || []).length
      ? '<div class="sub">Nothing to say about the file itself.</div>' : "")
    + said.map((file) =>
      `<div class="verdict-file"><div class="verdict-file-name">${escapeHtml(file.name)} `
      + `<span class="verdict-line ${escapeHtml(String(file.status).toLowerCase())}">`
      + `${escapeHtml(file.status)}</span></div>`
      + noteList(file.problems || [], "verdict-problems")
      + noteList(file.warnings || [], "verdict-notes") + "</div>").join("")
    + (quiet ? `<div class="sub">${quiet} other texture${quiet === 1 ? "" : "s"} with it: `
      + "nothing to say.</div>" : "");
}


$("verdict-body").addEventListener("click", (event) => {
  const link = event.target.closest("a[data-asset]");
  if (!link) return;
  event.preventDefault();
  selectAsset(Number(link.dataset.asset));
});


/* - versions, sign-off and accounts (W1, W2, W3, W8) */

const REVIEW_LABELS = { in_review: "In review", changes_requested: "Changes requested",
                        approved: "Approved" };
// The version rows are narrow: a short word, the full one in the tooltip.
const SHORT_REVIEW = { in_review: "In review", changes_requested: "Changes", approved: "Approved" };
const can = (permission) => !state.me || (state.me.can || []).includes(permission);
const shortTime = (iso) => String(iso || "").replace("T", " ").slice(0, 16);

function signedDelta(value, previous, unit = "") {
  const delta = Number(value || 0) - Number(previous || 0);
  if (!delta) return "same";
  const percent = previous ? Math.abs(delta / previous) * 100 : 0;
  const share = !previous ? ""
    : percent < 1 ? " (<1%)" : ` (${delta > 0 ? "+" : "-"}${Math.round(percent)}%)`;
  return `${delta > 0 ? "+" : "-"}${fmt(Math.abs(delta))}${unit}${share}`;
}

// What the artist changed since the version before: the server reads both files.
let changesTicket = 0;

async function loadChanges(asset) {
  const ticket = ++changesTicket;
  let result;
  let failed = "";
  try {
    result = await json(`/api/assets/${asset.id}/changes`);
  } catch (error) {
    failed = error.message;
  }
  const box = $("version-changes");
  if (ticket !== changesTicket || !box) return;      // another asset was picked meanwhile
  if (failed) {
    box.innerHTML = `<div class="sub">What changed is not known: ${escapeHtml(failed)}</div>`;
    return;
  }
  const said = result.changes || [];
  const checks = said.filter((item) => item.about === "gate");
  const lines = (items) => items.length
    ? `<ul>${items.map((item) => `<li>${escapeHtml(item.text)}</li>`).join("")}</ul>` : "";
  box.innerHTML = `<div class="changes-head">Since v${result.since_version}: `
    + `${escapeHtml(result.headline)}</div>`
    + lines(said.filter((item) => item.about !== "gate"))
    + (checks.length ? `<div class="changes-checks">The checks</div>${lines(checks)}` : "")
    + (result.unread || []).map((text) => `<div class="sub">Not compared: ${escapeHtml(text)}</div>`).join("")
    + (result.picture
      ? `<a href="/api/assets/${asset.id}/changes/picture" target="_blank" rel="noopener">`
        + `<img class="changes-picture" src="/api/assets/${asset.id}/changes/picture" `
        + `alt="Version ${result.since_version}, version ${result.version}, and where they differ"></a>`
        + '<div class="sub">Before, after, and where they differ (orange)</div>' : "");
}

function renderReview(asset) {
  const versions = (asset && asset.versions) || [];
  const list = $("version-list");
  if (!asset) {
    list.innerHTML = '<div class="empty">No asset selected.</div>';
    $("compare-tools").hidden = true;
    $("source-link").hidden = true;
    $("review-status").innerHTML = "";
    $("review-form").hidden = true;
    $("review-history").innerHTML = "";
    return;
  }
  const index = versions.findIndex((item) => item.id === asset.id);
  const previous = index > 0 ? versions[index - 1] : null;
  list.innerHTML = "";
  versions.slice().reverse().forEach((item) => {
    const row = document.createElement("button");
    row.type = "button";
    row.className = "version-row" + (item.id === asset.id ? " current" : "");
    row.dataset.id = item.id;
    const measured = item.kind === "mesh" ? `${fmt(item.triangle_count)} tris`
      : (item.analyse_note || item.kind);
    row.innerHTML = `<span class="v">v${item.version}</span>`
      + `<span class="what">${escapeHtml(measured)}`
      + (item.healed_from ? ' <span class="tag">healed</span>' : "")
      + (item.review_status ? ` <span class="review-chip ${escapeHtml(item.review_status)}"`
        + ` title="${escapeHtml(REVIEW_LABELS[item.review_status] || "")}">`
        + `${escapeHtml(SHORT_REVIEW[item.review_status] || "")}</span>` : "")
      + `</span><span class="when" title="${escapeHtml(shortTime(item.uploaded_at))}">`
      + `${escapeHtml(shortTime(item.uploaded_at).slice(5))}</span>`;
    row.addEventListener("click", () => { if (item.id !== asset.id) selectAsset(item.id); });
    list.appendChild(row);
  });
  if (previous) {
    const lines = [];
    if (asset.kind === "mesh" || previous.kind === "mesh") {
      lines.push(`triangles ${signedDelta(asset.triangle_count, previous.triangle_count)}`);
      lines.push(`vertices ${signedDelta(asset.vertex_count, previous.vertex_count)}`);
      lines.push(`material slots ${signedDelta(asset.material_slots, previous.material_slots)}`);
    }
    if (asset.kind === "texture" && asset.analyse_note !== previous.analyse_note) {
      lines.push(`size ${escapeHtml(previous.analyse_note)} -> ${escapeHtml(asset.analyse_note)}`);
    }
    lines.push(`file ${signedDelta(asset.filesize, previous.filesize, " bytes")}`);
    const delta = document.createElement("div");
    delta.className = "version-delta";
    delta.innerHTML = `<strong>v${asset.version} vs v${previous.version}:</strong> ${lines.join(" · ")}`;
    list.appendChild(delta);
    const changes = document.createElement("div");
    changes.id = "version-changes";
    changes.className = "version-changes";
    changes.innerHTML = '<div class="sub">Comparing the two files...</div>';
    list.appendChild(changes);
    loadChanges(asset);
  }
  const comparable = previous && previewable(asset) && (asset.kind === "mesh")
    && (previous.kind === "mesh");
  $("compare-tools").hidden = !comparable;
  $("compare-overlay").classList.toggle("active", state.compare === "overlay");
  $("compare-side").classList.toggle("active", state.compare === "side");

  const source = asset.source_path
    ? `${asset.source_path}${asset.source_rev ? asset.source_rev : ""}`
      + `${asset.changelist ? ` @${asset.changelist}` : ""}` : "";
  $("source-link").hidden = !source;
  // Break only after a slash: a path cut mid-name ("vase.ob / j") reads as two files.
  $("source-text").dataset.raw = source;
  $("source-text").textContent = source.replace(/\//g, "/\u200b");

  const review = asset.review;
  $("review-status").innerHTML = review
    ? `<span class="review-chip ${escapeHtml(review.status)}">${escapeHtml(REVIEW_LABELS[review.status])}</span>`
      + ` by ${escapeHtml(review.reviewer)}${review.verified ? "" : " (name typed, not signed in)"}`
      + ` · ${escapeHtml(shortTime(review.created_at))}`
      + (review.note ? `<div class="review-note">${renderMarkdown(review.note)}</div>` : "")
    : '<span class="review-chip none">Not reviewed</span>';
  $("review-form").hidden = !can("review");
  $("review-name").hidden = !!(state.me && state.me.signed_in);
  $("review-history").innerHTML = (asset.reviews || []).slice(1).map((item) =>
    `<div>${escapeHtml(shortTime(item.created_at))} · ${escapeHtml(REVIEW_LABELS[item.status])}`
    + ` by ${escapeHtml(item.reviewer)}</div>`).join("");
}

async function submitReview(status) {
  const asset = state.asset;
  if (!asset) return;
  const body = { status, note: $("review-note").value.trim() };
  if (!(state.me && state.me.signed_in)) {
    body.reviewer = $("review-name").value.trim() || $("note-author").value.trim();
    if (!body.reviewer) {
      $("status").textContent = "type your name to sign off";
      $("review-name").focus();
      return;
    }
  }
  try {
    await json(`/api/assets/${asset.id}/review`, {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
    });
    $("review-note").value = "";
    await refreshSelected();
    $("status").textContent = `${asset.filename} v${asset.version}: ${REVIEW_LABELS[status]}`;
  } catch (error) {
    $("status").textContent = `could not sign off: ${error.message}`;
  }
}

for (const button of document.querySelectorAll("#review-form button[data-status]")) {
  button.addEventListener("click", () => submitReview(button.dataset.status));
}

$("source-copy").addEventListener("click", async () => {
  const text = $("source-text").dataset.raw || "";
  try {
    await navigator.clipboard.writeText(text);
    $("status").textContent = `copied ${text}`;
  } catch (_) {
    $("status").textContent = text;   // no clipboard permission: at least show it
  }
});

function clearGhost() {
  if (state.sceneObjects.ghost) {
    disposeObject(state.sceneObjects.ghost);
    state.sceneObjects.ghost = null;
  }
}

async function compareWith(mode) {
  const asset = state.asset;
  if (!asset || !state.sceneObjects.model) return;
  clearGhost();
  if (state.compare === mode) {            // second click: off
    state.compare = null;
    frameObject(state.sceneObjects.model);
    renderReview(asset);
    return;
  }
  const versions = asset.versions || [];
  const index = versions.findIndex((item) => item.id === asset.id);
  const previous = index > 0 ? versions[index - 1] : null;
  if (!previous) return;
  state.compare = mode;
  renderReview(asset);
  $("status").textContent = `loading v${previous.version} to compare`;
  try {
    const other = await json(`/api/assets/${previous.id}`);
    const object = await fetchObject(other, "source");
    if (state.asset !== asset || state.compare !== mode) { disposeObject(object); return; }
    // Overlay: an unlit wireframe that reads through the model. Side by side: a
    // lit, solid orange copy, so its shape reads like the original's.
    const ghost = mode === "overlay"
      ? new THREE.MeshBasicMaterial({ color: 0xe0af68, wireframe: true, transparent: true,
                                      opacity: 0.55 })
      : new THREE.MeshStandardMaterial({ color: 0xe0af68, metalness: 0.05, roughness: 0.7 });
    object.traverse((node) => {
      if (node.isMesh && node.geometry && !node.geometry.attributes.normal) {
        node.geometry.computeVertexNormals();
      }
    });
    object.traverse((node) => { if (node.isMesh) node.material = ghost; });
    if (mode === "side") {
      const box = boxOf(state.sceneObjects.model);
      const width = box.getSize(new THREE.Vector3()).x || 1;
      object.position.x -= width * 1.5;
    }
    scene.add(object);
    state.sceneObjects.ghost = object;
    if (mode === "side") {
      // frameObject frames what it is given: hand it a box around both models.
      const frame = boxOf(state.sceneObjects.model)
        .union(boxOf(object));
      const proxy = new THREE.Mesh(new THREE.BoxGeometry(...frame.getSize(new THREE.Vector3()).toArray()));
      proxy.position.copy(frame.getCenter(new THREE.Vector3()));
      frameObject(proxy);
      proxy.geometry.dispose();
    }
    $("status").textContent = mode === "overlay"
      ? `v${previous.version} drawn as an orange wireframe over v${asset.version}`
      : `v${previous.version} (orange, left) beside v${asset.version}`;
  } catch (error) {
    state.compare = null;
    renderReview(asset);
    $("status").textContent = `could not load v${previous.version}: ${error.message}`;
  }
}

$("compare-overlay").addEventListener("click", () => { compareWith("overlay"); });
$("compare-side").addEventListener("click", () => { compareWith("side"); });

function showSignIn(message) {
  $("signin").hidden = false;
  $("signin-message").textContent = message || "";
  $("signin-user").focus();
}

function renderAccount() {
  const me = state.me;
  const host = $("account");
  if (!me || !me.accounts) {
    host.innerHTML = "";
    $("note-author").hidden = false;
    return;
  }
  if (me.signed_in) {
    host.innerHTML = `<span class="who">${escapeHtml(me.user.display_name || me.user.username)}`
      + ` <span class="role">${escapeHtml(me.user.role)}</span></span>`
      + '<button id="signout" class="chip xs" type="button">Sign out</button>';
    $("signout").addEventListener("click", async () => {
      await fetch("/api/session", { method: "DELETE" });
      window.location.reload();
    });
  } else {
    host.innerHTML = '<button id="signin-open" class="chip xs" type="button">Sign in</button>';
    $("signin-open").addEventListener("click", () => showSignIn(""));
  }
  // Signed in, a note's author is the account; the typed name would be ignored.
  $("note-author").hidden = !!me.signed_in;
}

$("signin").addEventListener("submit", async (event) => {
  event.preventDefault();
  $("signin-message").textContent = "";
  const response = await fetch("/api/session", {
    method: "POST", headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ username: $("signin-user").value.trim(),
                           password: $("signin-password").value }),
  });
  $("signin-password").value = "";
  if (!response.ok) {
    let detail = response.statusText;
    try { detail = (await response.json()).error || detail; } catch (_) { /* not JSON */ }
    $("signin-message").textContent = detail;
    return;
  }
  window.location.reload();
});
$("signin-cancel").addEventListener("click", () => { $("signin").hidden = true; });


/* - boot */

resize();
animate();
(async () => {
  try {
    state.me = await (await fetch("/api/me")).json();
    renderAccount();
    if (state.me.accounts && !state.me.role) {
      $("status").textContent = "sign in to see the library";
      showSignIn("");
      return;
    }
    const health = await json("/api/health");
    state.maxUpload = Number(health.max_upload_bytes) || 0;
    setStatus(health.auth ? "token mode" : "solo mode");
    $("exposure-warning").hidden = !(health.exposed && !health.auth);
    await refreshAssets();

    // ?live=0 turns the stream off: headless screenshots and kiosk displays never
    // finish loading while an EventSource holds the connection open.
    const params = new URLSearchParams(location.search);
    if (params.get("live") !== "0") connectLive();

    // After the first API call, so a token prompt appears once, not per panel.
    const requestedTab = (params.get("tab") || window.location.hash || "")
      .replace(/^#/, "").toLowerCase();
    if (requestedTab === "rules" || requestedTab === "budgets") {
      setTab("rules");
    } else {
      loadRules();        // fetch on load, as specified: the panel is pre-populated
    }

    // ?find=<depot path or file name>: the link an AssetHealth alert carries.
    // The newest version whose depot path, or else whose name, matches.
    const find = (params.get("find") || "").trim();
    if (find && !params.get("asset")) {
      const norm = (text) => String(text || "").replace(/\\/g, "/").toLowerCase();
      const name = norm(find).split("/").pop();
      const hit = (state.assets || []).find((item) => item.source_path && norm(item.source_path) === norm(find))
        || (state.assets || []).find((item) => norm(item.filename) === name);
      if (hit) await selectAsset(hit.id);
      else $("status").textContent = `${find} is not in the workstation yet`;
    }

    // ?asset=<id> is a shareable review link: "look at asset 12, LOD2".
    const wanted = Number(params.get("asset"));
    if (Number.isFinite(wanted) && wanted > 0) {
      await selectAsset(wanted);
      const noteId = Number(params.get("note"));
      if (Number.isFinite(noteId) && noteId > 0 && state.asset) {
        // ?note=<id>: open the view the note was pinned in, on any machine.
        const note = (state.asset.notes || []).find((item) => item.id === noteId);
        if (note && note.pin) {
          await waitForModel();
          await showNoteView(note);
        }
      }
      const level = params.get("lod");
      if (level) {
        const button = Array.from($("lod-buttons").children)
          .find((child) => child.dataset.level === level
                        || child.textContent.startsWith(level));
        if (button) button.click();
      }
    }
  } catch (error) {
    $("status").textContent = `cannot reach the server: ${error.message}`;
  }
})();

/* - resizable side panels: drag an edge; the sizes are kept in this browser.
 * The right panel was a fixed 250 px, cramped once the bake options grew. */
(() => {
  const root = document.documentElement;
  const layout = document.querySelector("main.layout");
  if (!layout) return;
  const KEY = "agk.viewer.panels";
  const limits = { "--rail": [170, 560], "--side": [220, 720], "--notes-height": [120, 700] };
  let sizes = {};
  try { sizes = JSON.parse(localStorage.getItem(KEY) || "{}") || {}; } catch (_error) { sizes = {}; }
  const apply = () => {
    for (const name of Object.keys(limits)) {
      const value = Number(sizes[name]);
      if (Number.isFinite(value) && value > 0) root.style.setProperty(name, `${value}px`);
      else root.style.removeProperty(name);
    }
    window.dispatchEvent(new Event("resize"));     // the 3D view follows its box
  };
  const save = () => { try { localStorage.setItem(KEY, JSON.stringify(sizes)); } catch (_error) { /* private mode */ } };
  const wire = (id, name, measure) => {
    const handle = $(id);
    if (!handle) return;
    handle.addEventListener("pointerdown", (event) => {
      event.preventDefault();
      handle.setPointerCapture(event.pointerId);
      handle.classList.add("dragging");
      document.body.classList.add("resizing");
      const move = (moved) => {
        const box = layout.getBoundingClientRect();
        const [low, high] = limits[name];
        // Leave the 3D view at least 320 px.
        const most = name === "--notes-height" ? box.height - 160 : box.width - 320 - 200;
        sizes[name] = Math.round(Math.max(low, Math.min(high, most, measure(moved, box))));
        apply();
      };
      const done = () => {
        handle.classList.remove("dragging");
        document.body.classList.remove("resizing");
        handle.removeEventListener("pointermove", move);
        handle.removeEventListener("pointerup", done);
        handle.removeEventListener("pointercancel", done);
        save();
      };
      handle.addEventListener("pointermove", move);
      handle.addEventListener("pointerup", done);
      handle.addEventListener("pointercancel", done);
    });
    handle.addEventListener("dblclick", () => { delete sizes[name]; apply(); save(); });
  };
  wire("split-left", "--rail", (event, box) => event.clientX - box.left);
  wire("split-right", "--side", (event, box) => box.right - event.clientX);
  wire("split-notes", "--notes-height", (event, box) => box.bottom - event.clientY);
  apply();
})();
