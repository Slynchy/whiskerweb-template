import {
  BatchedMesh3DComponent,
  BloomEffect,
  buttonify,
  buttonify3D,
  ConeShape,
  Container,
  Engine,
  FlatMaterial,
  GameObject3D,
  Graphics,
  Helpers,
  IAssetDescriptor,
  Light3DComponent,
  LoaderType,
  Material3D,
  Matrix,
  Mesh3DComponent,
  Model3DComponent,
  OrbitCameraComponent,
  ParticleSystem3DComponent,
  Point,
  Sprite3DComponent,
  State,
  Text,
  Texture,
  TGeometry3DSpec,
  TMaterial3DSpec,
  Vector3,
} from "whiskerweb";
import { SpinComponent } from "./SpinComponent";

/**
 * Sample assets (see src/assets/CREDITS.md). Models and environments are loaded like
 * any other asset, then read back by key.
 */
const ASSETS: IAssetDescriptor[] = [
  { key: "cesiumMan", path: "models/CesiumMan.glb", type: LoaderType.MODEL },
  { key: "fox", path: "models/Fox.glb", type: LoaderType.MODEL },
  { key: "milkTruck", path: "models/CesiumMilkTruck.glb", type: LoaderType.MODEL },
  { key: "sky", path: "env/sky.hdr", type: LoaderType.ENVIRONMENT },
];

/**
 * Phones and tablets have very dense screens and far less GPU power than a desktop, so
 * the demo runs a lighter configuration there. Everything it changes is marked with
 * LOW_POWER below; in rough order of how much each one saves:
 *   1. the 3D resolution limit (fewer pixels to shade)
 *   2. no bloom (no extra full-screen HDR passes)
 *   3. cheaper shadows (smaller maps, fewer cascades, fewer casters)
 */
const LOW_POWER = Helpers.isMobile();

const WALK_RADIUS = 3;
const DRIVE_RADIUS = 9;
const RING_COUNT = LOW_POWER ? 240 : 480;
const RING_RADIUS = 14;

/**
 * A tour of whiskerweb's 3D support: glTF models and animation, lights and shadows, an
 * HDR sky, PBR / toon / unlit materials, instancing, particles, 3D picking, and a 2D HUD
 * drawn over the 3D view.
 */
export class Demo3DState extends State {
  private walker: GameObject3D;
  private truck: GameObject3D;
  private fox: GameObject3D;
  private ring: BatchedMesh3DComponent;
  private foxMaterial: FlatMaterial;
  private bloom: BloomEffect;

  private hud: Container;
  private infoText: Text;
  private foxButton: Container;
  private walkerLabel: Text;

  private time: number = 0;
  private foxClip: number = 0;

  // Scratch objects, reused every frame so stepping allocates nothing
  private readonly labelAnchor: Vector3 = new Vector3();
  private readonly labelPoint: Point = new Point();
  private readonly ringPosition = { x: 0, y: 0, z: 0 };
  private readonly ringRotation = { x: 0, y: 0, z: 0 };

  preload(_engine: Engine): Promise<void> {
    return _engine.loadAssets(ASSETS);
  }

  onAwake(_engine: Engine, _params?: unknown): void {
    // The scene's 3D view is created on first use; createView3D lets us pick its
    // options up front. 2D objects added to the scene draw over it.
    const view = this.scene.createView3D({
      // 3D cost scales with the pixels shaded, so cap the scene's resolution (in
      // texels per CSS pixel). The 2D HUD is unaffected and stays sharp.
      maxResolution: LOW_POWER ? 1.5 : 2,
      shadowQuality: LOW_POWER ? "medium" : "high",
      // An HDR sky holds light brighter than white, so use a filmic curve
      toneMapping: "aces",
      exposure: 0.8,
    });
    // Lights the scene from every direction (and shows in reflections); `true` also
    // draws it as the skybox
    this.scene.setEnvironment3D("sky", true);

    this.createLights();
    this.createGround();
    this.createModels();
    this.createShapes();
    this.createInstancedRing();
    this.createParticles();
    if (!LOW_POWER) this.createBloom(_engine);
    this.createHUD();

    // The scene's built-in camera, driven by the mouse / touch. The field of view is
    // vertical, so a portrait screen sees a narrow slice: start further back there.
    const renderManager = _engine.getRenderManager();
    const portrait = renderManager.height > renderManager.width;
    this.scene.camera3d.position.set(0, portrait ? 9 : 5, portrait ? 26 : 13);
    const cameraRig = new GameObject3D("CameraRig");
    cameraRig.addComponent(
      new OrbitCameraComponent({
        target: { x: 0, y: 1, z: 0 },
        enableDamping: true,
        minDistance: 3,
        maxDistance: 40,
        maxPolarAngle: Math.PI / 2 - 0.05, // stay above the ground
      }),
    );
    this.scene.addObject(cameraRig);

    this.onResize(_engine);
    _engine.getTicker().start();
    console.log("3D demo running. View3D: %o", view);
  }

  private createLights(): void {
    const sun = new GameObject3D("Sun");
    sun.addComponent(
      new Light3DComponent({
        type: "directional",
        color: 0xfff2dc,
        intensity: 3,
        castShadow: true,
        // Cascades keep shadows sharp near the camera across a large scene. Each one
        // is another pass over the shadow casters, so use fewer on LOW_POWER devices.
        shadow: {
          cascades: LOW_POWER ? 2 : 3,
          maxDistance: LOW_POWER ? 40 : 60,
        },
      }),
    );
    // A directional light shines along its object's forward axis: aim it with lookAt
    sun.position.set(10, 16, 8);
    sun.lookAt({ x: 0, y: 0, z: 0 });
    this.scene.addObject(sun);

    const lamp = new GameObject3D("Lamp");
    lamp.addComponent(
      new Light3DComponent({
        type: "point",
        color: 0x66ccff,
        intensity: 12,
        range: 9,
      }),
    );
    lamp.position.set(-5, 2.5, -3);
    this.scene.addObject(lamp);
  }

  private createGround(): void {
    const ground = new GameObject3D("Ground");
    ground.addComponent(
      new Mesh3DComponent({
        geometry: { type: "plane", width: 60, height: 60 },
        material: { baseColor: 0x7f8f6a, roughness: 0.95, metallic: 0 },
        // A plane faces +Z; turn it flat to make a floor
        rotation: { x: -Math.PI / 2, y: 0, z: 0 },
        castShadow: false,
      }),
    );
    this.scene.addObject(ground);
  }

  private createModels(): void {
    // A skinned, animated character. glTF files come in any unit, so fitHeight scales
    // it to a known size and align stands it on the object's position.
    this.walker = new GameObject3D("Walker");
    this.walker.addComponent(
      new Model3DComponent({
        source: "cesiumMan",
        fitHeight: 1.8,
        align: "floor",
        autoPlay: true,
      }),
    );
    this.scene.addObject(this.walker);

    // A model whose nodes are animated (the wheels turn)
    this.truck = new GameObject3D("Truck");
    this.truck.addComponent(
      new Model3DComponent({
        source: "milkTruck",
        fitSize: 4,
        align: "floor",
        autoPlay: "Wheels",
      }),
    );
    this.scene.addObject(this.truck);

    // A model with several clips. Fox.glb has no vertex normals, which @pixi/3d 0.1
    // can't light correctly yet, so it gets an unlit copy of its material, applied to
    // this model only (the other models from the source would keep the original).
    const foxSource = ENGINE.getModel("fox");
    this.foxMaterial = new FlatMaterial({
      baseColorTexture: foxSource.material["fox_material"].textures.baseColor,
    });
    this.fox = new GameObject3D("Fox");
    const foxModel = new Model3DComponent({
      source: foxSource,
      fitHeight: 1.1,
      align: "floor",
      autoPlay: "Survey",
      materials: { fox_material: this.foxMaterial },
    });
    this.fox.addComponent(foxModel);
    this.fox.position.set(-4, 0, 3);
    this.fox.rotation.y = Math.PI / 3;
    this.scene.addObject(this.fox);

    // 3D picking: click the fox to cross-fade to its next clip
    buttonify3D(this.fox, { onFire: () => this.nextFoxClip() });

    // A picture inside the scene: a billboard that 3D geometry can hide
    const sign = new GameObject3D("Sign");
    sign.addComponent(
      new Sprite3DComponent({
        texture: "whiskerweb",
        height: 1.2,
        billboardMode: "cylindrical",
        anchor: { x: 0.5, y: 1 },
      }),
    );
    sign.position.set(-4, 2.6, 3);
    this.scene.addObject(sign);
  }

  private createShapes(): void {
    const shapes: Array<{ geometry: TGeometry3DSpec; material: TMaterial3DSpec }> = [
      // Polished metal: reflects the sky
      {
        geometry: { type: "sphere", radius: 0.8 },
        material: { baseColor: 0xffffff, metallic: 1, roughness: 0.08 },
      },
      // A textured crate. Textures can be passed directly, or by the key of a loaded
      // asset (baseColorTexture: "myTextureKey"). Cube faces map images upside down
      // unless flipped.
      {
        geometry: { type: "cube", width: 1.3, height: 1.3, depth: 1.3 },
        material: {
          baseColorTexture: Demo3DState.createCrateTexture(),
          roughness: 0.7,
          uvTransform: new Matrix(1, 0, 0, -1, 0, 1),
        },
      },
      {
        geometry: { type: "torusKnot", radius: 0.55, tube: 0.2 },
        material: { type: "toon", baseColor: 0xff7a59, bands: 3 },
      },
      {
        geometry: { type: "capsule", radius: 0.45, height: 1.8 },
        material: { baseColor: 0x4a90d9, metallic: 0.2, roughness: 0.35 },
      },
      // Glowing: emissive strength above 1 is what the bloom effect picks up
      {
        geometry: { type: "icosahedron", radius: 0.8, detail: 0 },
        material: {
          baseColor: 0x222222,
          flatShading: true,
          emissive: { color: 0x7dffb0, strength: 3 },
        },
      },
      {
        geometry: { type: "cone", radius: 0.7, height: 1.6 },
        material: { type: "phong", baseColor: 0xd9c24a, shininess: 60 },
      },
    ];

    shapes.forEach((shape, i) => {
      const obj = new GameObject3D(`Shape${i}`);
      const mesh = new Mesh3DComponent({
        geometry: shape.geometry,
        material: shape.material,
      });
      obj.addComponent(mesh);
      obj.addComponent(new SpinComponent(0.4 + i * 0.15));
      obj.position.set((i - (shapes.length - 1) / 2) * 2.6, 1.3, -6);
      this.scene.addObject(obj);

      // Click a shape to reverse its spin; hovering brightens it
      const spin = obj.getComponent(SpinComponent);
      const baseScale = 1;
      buttonify3D(obj, {
        onFire: () => (spin.speed = -spin.speed),
        onPointerOver: () => obj.scale.set(baseScale * 1.15),
        onPointerOut: () => obj.scale.set(baseScale),
      });
    });
  }

  private static createCrateTexture(): Texture {
    const canvas = document.createElement("canvas");
    canvas.width = canvas.height = 128;
    const ctx = canvas.getContext("2d");
    ctx.fillStyle = "#b9824a";
    ctx.fillRect(0, 0, 128, 128);
    ctx.strokeStyle = "#6b4423";
    ctx.lineWidth = 10;
    ctx.strokeRect(5, 5, 118, 118);
    ctx.lineWidth = 6;
    ctx.beginPath();
    ctx.moveTo(10, 10);
    ctx.lineTo(118, 118);
    ctx.stroke();
    ctx.fillStyle = "#3b2412";
    ctx.font = "bold 30px sans-serif";
    ctx.textAlign = "center";
    ctx.fillText("UP", 64, 40);
    return Texture.from(canvas);
  }

  private createInstancedRing(): void {
    // Hundreds of copies from one scene node, drawn in a single call
    const ringObject = new GameObject3D("Ring");
    this.ring = new BatchedMesh3DComponent({
      size: RING_COUNT,
      geometry: { type: "cube", width: 0.35, height: 0.35, depth: 0.35 },
      material: { baseColor: 0xf2f2f2, roughness: 0.4, metallic: 0.1 },
      // Hundreds of tiny shadow casters are drawn again for every shadow cascade
      castShadow: !LOW_POWER,
    });
    ringObject.addComponent(this.ring);
    this.scene.addObject(ringObject);
    this.updateRing();
  }

  private updateRing(): void {
    const pos = this.ringPosition;
    const rot = this.ringRotation;
    for (let i = 0; i < RING_COUNT; i++) {
      const angle = (i / RING_COUNT) * Math.PI * 2;
      const wave = Math.sin(angle * 8 + this.time * 2);
      pos.x = Math.cos(angle) * RING_RADIUS;
      pos.z = Math.sin(angle) * RING_RADIUS;
      pos.y = 1.2 + wave * 0.6;
      rot.x = this.time + angle;
      rot.y = angle * 3;
      this.ring.setTransformAt(i, pos, rot, 0.7 + wave * 0.3);
    }
  }

  private createParticles(): void {
    // Particles default to a hard white square; draw a soft dot instead
    const canvas = document.createElement("canvas");
    canvas.width = canvas.height = 64;
    const ctx = canvas.getContext("2d");
    const gradient = ctx.createRadialGradient(32, 32, 0, 32, 32, 32);
    gradient.addColorStop(0, "rgba(255,255,255,1)");
    gradient.addColorStop(0.4, "rgba(255,255,255,0.5)");
    gradient.addColorStop(1, "rgba(255,255,255,0)");
    ctx.fillStyle = gradient;
    ctx.fillRect(0, 0, 64, 64);

    const fire = new GameObject3D("Fire");
    fire.addComponent(
      new ParticleSystem3DComponent({
        texture: Texture.from(canvas),
        blendMode: "add",
        billboard: "cylindrical",
        capacity: 400,
        emitRate: 90,
        shape: new ConeShape({ angle: 12, radius: 0.25 }),
        life: [0.6, 1.1],
        speed: [1.4, 2.2],
        size: [0.5, 0.8],
        sizeEnd: [0.05, 0.2],
        alpha: 0.7,
        alphaEnd: 0,
        color: 0xffd98a,
        colorEnd: 0xd12b06,
        drag: 1.4,
        prewarm: 1,
      }),
    );
    fire.position.set(4.5, 0.1, 3);
    this.scene.addObject(fire);
  }

  private createBloom(_engine: Engine): void {
    // Post-processing is a list of passes on the view. Bloom works best on the linear
    // image before tone mapping, which needs float render targets: always available on
    // WebGPU, and on WebGL2 when this extension is present.
    const gl = (
      _engine.getRenderManager().getRenderer() as unknown as {
        gl?: WebGL2RenderingContext;
      }
    ).gl;
    const canDrawFloat = !gl || Boolean(gl.getExtension("EXT_color_buffer_float"));
    this.bloom = new BloomEffect({
      stage: canDrawFloat ? "beforeToneMapping" : "afterToneMapping",
      intensity: 0.6,
    });
    this.scene.view3d.passes = [this.bloom];
  }

  private createHUD(): void {
    // Ordinary 2D objects. Added to the same scene, they draw over the 3D view.
    this.hud = new Container();
    this.infoText = new Text({
      text: "",
      style: { fill: 0xffffff, fontSize: 16, fontFamily: "sans-serif" },
    });
    this.infoText.position.set(14, 10);
    const panel = new Graphics()
      .roundRect(0, 0, 340, 96, 10)
      .fill({ color: 0x000000, alpha: 0.5 });
    this.hud.addChild(panel, this.infoText);
    this.scene.addObject(this.hud);

    // A 2D button controlling the 3D scene
    this.foxButton = new Container();
    const buttonText = new Text({
      text: "Next fox animation",
      style: { fill: 0xffffff, fontSize: 16, fontFamily: "sans-serif" },
    });
    buttonText.position.set(16, 10);
    this.foxButton.addChild(
      new Graphics().roundRect(0, 0, 190, 40, 10).fill({ color: 0x3a6ea5 }),
      buttonText,
    );
    buttonify(this.foxButton, { onFire: () => this.nextFoxClip() });
    this.scene.addObject(this.foxButton);

    // A 2D label that follows a 3D object
    this.walkerLabel = new Text({
      text: "Cesium Man",
      style: {
        fill: 0xffffff,
        fontSize: 14,
        fontFamily: "sans-serif",
        stroke: { color: 0x000000, width: 3 },
      },
    });
    this.walkerLabel.anchor.set(0.5, 1);
    this.scene.addObject(this.walkerLabel);
    this.updateInfo();
  }

  private nextFoxClip(): void {
    const model = this.fox.getComponent(Model3DComponent);
    const names = model.animationNames;
    this.foxClip = (this.foxClip + 1) % names.length;
    // Cross-fades from whatever is playing over 0.35 seconds
    model.play(names[this.foxClip], { fade: 0.35 });
    this.updateInfo();
  }

  private updateInfo(): void {
    const model = this.fox.getComponent(Model3DComponent);
    this.infoText.text = [
      "whiskerweb 3D demo",
      Helpers.isTouchDevice()
        ? "Drag to orbit, pinch to zoom and pan"
        : "Drag to orbit, scroll to zoom, right-drag to pan",
      Helpers.isTouchDevice()
        ? "Tap the fox or a shape"
        : "Click the fox or a shape",
      `Fox animation: ${model.currentAnimation}`,
    ].join("\n");
  }

  onStep(_engine: Engine): void {
    // Steps every GameObject / GameObject3D in the scene (and so their components)
    super.onStep(_engine);
    if (!this.walker) return;

    const seconds = _engine.getTicker().deltaMS / 1000;
    this.time += seconds;

    // Walk in a circle. Models face +Z, so turn to face along the path.
    const walkAngle = this.time * 0.45;
    this.walker.position.set(
      Math.cos(walkAngle) * WALK_RADIUS,
      0,
      Math.sin(walkAngle) * WALK_RADIUS,
    );
    this.walker.rotation.y = -walkAngle;

    const driveAngle = -this.time * 0.3;
    this.truck.position.set(
      Math.cos(driveAngle) * DRIVE_RADIUS,
      0,
      Math.sin(driveAngle) * DRIVE_RADIUS,
    );
    this.truck.rotation.y = Math.PI - driveAngle;

    this.updateRing();

    // Place the 2D label above the walker's head. worldToScreen returns null when the
    // point is behind the camera.
    this.walker.toGlobal(this.labelAnchor.set(0, 2.05, 0), this.labelAnchor);
    const screen = this.scene.view3d.worldToScreen(
      this.labelAnchor,
      this.labelPoint,
    );
    this.walkerLabel.visible = screen !== null;
    if (screen) this.walkerLabel.position.copyFrom(screen);
  }

  onResize(_engine: Engine, _params?: unknown): void {
    if (!this.hud) return;
    const renderManager = _engine.getRenderManager();
    // Below the FPS tracker, which sits in the top-left corner
    this.hud.position.set(16, 64);
    this.foxButton.position.set(
      renderManager.width - 190 - 16,
      renderManager.height - 40 - 16,
    );
  }

  onDestroy(_engine: Engine): void {
    // Destroys the scene's objects, 2D and 3D alike (and with them their components)
    super.onDestroy(_engine);
    // Things this state made itself and handed to the scene are its own to clean up.
    // The loaded models stay cached; unload them with ENGINE.unloadAndDestroyAsset(key).
    if (this.foxMaterial) this.foxMaterial.destroy();
    if (this.bloom) this.bloom.destroy();
    this.walker = this.truck = this.fox = null;
    this.hud = null;
  }
}
