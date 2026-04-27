# virtualhome domain knowledge

## Morning Routine – General Activity Sequence

- A typical morning routine involves sequential activities: waking up → walking to kitchen → preparing a hot beverage → consuming it.
- Common sub-steps for walking to kitchen: character starts in bedroom, navigates through hallway or directly to kitchen area.
- Realistic ordering constraint: a person must physically reach the kitchen before interacting with any kitchen objects (kettle, mug, coffee, etc.).

## Making Coffee with a Kettle – Action Sequence

- Realistic step-by-step sequence for kettle-based coffee: (1) walk to/find kettle, (2) fill kettle with water (interact with sink/tap), (3) switch on / plug in kettle, (4) wait for water to boil, (5) find/grab mug, (6) add coffee grounds or instant coffee to mug, (7) pour hot water from kettle into mug, (8) optionally add milk/sugar, (9) pick up mug and drink.
- Key object dependencies: kettle must contain water before it can be switched on; mug must exist and be accessible; coffee ingredient (instant coffee, grounds, or pod) must be present.
- Electric kettle boil time: typically 2–4 minutes for a full kettle (1–1.7 L) at standard household voltage.

## Common Household Objects – Kitchen

- Key kitchen objects relevant to coffee-making: kettle (electric or stovetop), mug/cup, sink/faucet, coffee (instant powder, grounds, or pods), spoon, milk carton, sugar bowl, countertop/table surface.
- Objects must be in a plausible location: kettle typically on countertop or near sink; mugs in cupboard or on counter; coffee in cupboard or on shelf.
- A character must **grab** an object before they can **use** or **pour** it; containers (kettle, mug) must be **open** or have lids removed before filling/pouring.

## Drinking Action – Realism Constraints

- To drink coffee: character must be holding the mug, mug must contain liquid (coffee + hot water), and the character should be in a seated or standing position near a surface.
- Drinking is typically the final action in the coffee-making sequence; it is unrealistic to drink before the beverage is prepared.
- A single cup of coffee volume is ~240 mL (8 oz); drinking duration in simulation is typically represented as a single discrete action step.

## Navigation & Spatial Realism

- Characters must **walk to** a room or object before interacting with it; skipping navigation steps (e.g., interacting with kitchen objects while still in bedroom) is unrealistic.
- Typical home layout: bedroom → hallway → kitchen; distance implies at least one explicit walk/move action between rooms.
- Objects in closed containers (cupboards, fridges) require an **open** action before the character can **grab** items inside.
