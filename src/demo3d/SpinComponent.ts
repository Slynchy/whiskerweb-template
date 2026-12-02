import { Component3D, System } from "whiskerweb";

/**
 * An example of writing your own 3D component: data lives on the component, per-frame
 * logic lives in its system.
 */
export class SpinSystem extends System {
  public static onStep(_dt: number, _component: SpinComponent): void {
    const seconds = ENGINE.getTicker().deltaMS / 1000;
    _component.parent.rotation.y += _component.speed * seconds;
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
