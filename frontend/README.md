# LUNAV

LUNAV is a lunar landing planner designed for the NASA Space Apps Lunar Landing Site Navigator challenge. It helps mission planners, educators, and the public compare sites and touchdown dates near the Moon’s south pole, where local terrain can block sunlight and direct views of Earth.

## Compare a landing scenario

1. Pick a point on the 3D Moon, set a touchdown time in UTC, and choose a surface stay duration.
2. Select **Compare an alternative**, then change the landing site, touchdown time, or both.
3. Scrub through the stay to see where the Sun and Earth sit relative to each site’s terrain horizon. Both timelines use hours after touchdown so scenarios with different dates can be compared side by side.
4. Compare sunlight hours, Earth visibility hours, the longest interruptions, and the time until the next loss of sunlight or Earth visibility.

For a demo, delay the original touchdown, then try a nearby site on the delayed date. The comparison shows how much time each change gains or loses.

## How it works

| Layer | Planned stack | Role |
| --- | --- | --- |
| Interface | Svelte, Vite, CesiumJS | 3D lunar map, scenario comparison, and shared timeline |
| Analysis | Python, FastAPI, SpiceyPy | Sun and Earth azimuth and elevation, terrain clearance, and visibility windows |
| Terrain | LRO LOLA elevation data, Rasterio, NumPy | Local horizon profile and slope calculations |

SPICE provides the Sun and Earth directions at each time. LUNAV compares each object's elevation with the terrain horizon at the same azimuth. The result estimates geometric visibility to the centre of the object. Sunlight hours indicate potential solar access, and Earth visibility indicates potential direct communication windows. Terrain coverage gaps are shown as unknown.

## Project scope

The first milestone is a working site and date comparison. Follow-on features include:

1. **Flight planning** from a supported Earth launchpad, with compatible departure opportunities, trajectory samples, and propellant estimates where mission data supports them.
2. **Surface planning** with evidence of local resources such as water ice, plus rover routes, travel times, and battery estimates where terrain and vehicle data support them.

## Data references

1. [NASA Space Apps Lunar Landing Site Navigator](https://www.spaceappschallenge.org/2026/challenges/lunar-landing-site-navigator/)
2. [NASA JPL SPICE tutorials](https://naif.jpl.nasa.gov/naif/tutorials.html)
3. [NASA LOLA landing site elevation models](https://pgda.gsfc.nasa.gov/data/LOLA_5mpp/)
4. [Cesium Moon terrain](https://cesium.com/blog/2024/08/06/introducing-cesium-moon-terrain/)
