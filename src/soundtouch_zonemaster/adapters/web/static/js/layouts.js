// The ways several speakers can stand in one room, and the places each of them has.

// Every place of the room from its front to its back, with the person's seat among them; the plan is
// built in this order, so the keyboard and a screen reader walk through the room the same way.
const ROOM = ["left", "centre", "right", "bass", "sideLeft", "seat", "sideRight", "backLeft", "backCentre", "backRight"];

const FRONT = ["left", "centre", "right"];
const BACK = ["backLeft", "backRight"];

const withBass = ({ number, places }) => ({ number: number.replace(".0", ".1"), places: [...places, "bass"] });
const withoutAndWithBass = (layout) => [layout, withBass(layout)];

/** ``number`` is the layout's own name everywhere (full speakers, a point, bass speakers). */
export const LAYOUTS = [
  ...withoutAndWithBass({ number: "2.0", places: ["left", "right"] }),
  ...withoutAndWithBass({ number: "3.0", places: FRONT }),
  ...withoutAndWithBass({ number: "4.0", places: ["left", "right", ...BACK] }),
  ...withoutAndWithBass({ number: "5.0", places: [...FRONT, ...BACK] }),
  withBass({ number: "6.0", places: [...FRONT, ...BACK, "backCentre"] }),
  withBass({ number: "7.0", places: [...FRONT, ...BACK, "sideLeft", "sideRight"] }),
];

/** What stands in the room with ``layout``, the seat included, from the front to the back. */
export const inTheRoom = ({ places }) => ROOM.filter((name) => name === "seat" || places.includes(name));
