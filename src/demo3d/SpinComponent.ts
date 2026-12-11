import { Component3D, System } from "whiskerweb";

/**
 * An example of writing your own 3D component: data lives on the component, per-frame
 * logic lives in its system.
 */
export class SpinSystem extends System {
  public static onStep(_dt: number, _component: SpinComponent): void {
    // A 3D component's system is handed the frame's length in seconds
    _component.parent.rotation.y += _component.speed * _dt;
  }
}

/**
 * Spins its GameObject3D around the Y axis
 */
export class SpinComponent extends Component3D {
  public static readonly id: string = "SpinComponent";
  protected static readonly _system: typeof System = SpinSystem;

  /**
   * @param speed Radians per second
   */
  constructor(public speed: number = 1) {
    super();
  }
}
