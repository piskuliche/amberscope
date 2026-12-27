# What each analysis computes and how to read it

This page takes each analysis in turn: the question it answers, exactly what is computed, the
columns of the file it writes, a worked example, and the ways the number can mislead. For how to
attach analyses to a run see {doc}`injection`; for a finished run see {doc}`rerun`.

The examples come from one absolute binding free-energy calculation of the TYK2 ligand ejm31:
three trials of the complex leg and three of the ligand-in-water leg, 36 λ windows each. The first
window (ligand fully coupled) and the last (fully decoupled) were analysed, 100 frames 100 ps
apart. The replica-exchange section adds two solvation runs of the same ligand.

## Which output answers which question

| Question | Output | Look at |
|---|---|---|
| Did the ligand stay in its pose? | `scope-ligand-pose-rmsd` | stays low and flat |
| Did the ligand change shape? | `ligand-rmsd` | compare with the ligand-only leg |
| Did the pocket change? | `binding-site-rmsd`, `binding-site-rmsf` | jumps, not the absolute level |
| Which residues hold the ligand? | `contact-frequency-summary` | high occupancy in every trial |
| Are the key hydrogen bonds kept? | `contact-frequency-summary` (`HBAcceptor`, `HBDonor`) | occupancy per trial |
| Is a water or a charged group part of the binding? | `protein-ligand-water-bridges`, `protein-ligand-salt-bridges` | the same partner in most frames |
| Which ligand torsions flip? | `ligand-rotatable-bond-dihedrals` | more than one populated angle |
| Do the trials agree? | `scope-trial-stats` | `trial_spread_range` |
| Did replica exchange connect the ends? | `scope-rem-summary` | `round_trips` |

## What every trajectory analysis assumes

- **One window, one file.** Each analysis reads the trajectory of one λ window. With replica
  exchange that file holds frames from whichever walkers visited the window, so it is the ensemble
  at that λ, not one continuous path.
- **Frames as stored.** Coordinates are read as the engine wrote them. An analysis that compares
  the ligand with the protein is only right while the two are stored in the same periodic image.
  The contact and pose-RMSD nodes log a warning naming the number of frames where they are not;
  they do not move atoms. The bridge and hydrogen-bond analyses use minimum-image distances and are
  not affected.
- **Selections are MDAnalysis selections**, not Amber masks.
- **The decoupled window is not a bound state.** There the ligand does not interact with its
  surroundings and is held only by its restraints. Numbers from that window describe the restraint,
  not binding.

## RMSD

**Question.** Did the ligand, the protein or the pocket move away from where production started?

**Preset.** `AnalysisSpec.rmsd()`, part of `AnalysisSpec.default()`.

| Output | Atoms measured | Fitted on | Answers |
|---|---|---|---|
| `ligand-rmsd` | ligand heavy atoms | the same atoms | Did the ligand change shape? Blind to the ligand moving as a whole. |
| `scope-ligand-pose-rmsd` | ligand heavy atoms | protein backbone | Did the ligand move in the pocket? Complex legs only. |
| `protein-rmsd` | protein backbone | the same atoms | Did the protein fold drift? |
| `binding-site-rmsd` | heavy atoms of every residue with an atom within 5 Å of the ligand | protein backbone | Did the pocket rearrange? |

All four are in Å, unweighted, written as `frame time_ps value`. The pocket residues are chosen
once, in the reference structure, and whole residues are taken.

**The reference.** Each value is the deviation from the run's reference structure: the coordinates
the engine was given as its reference for that trial, which is the structure production started
from. The first frame is therefore not zero. When that file is not available to the analysis, the
first analysed frame is the reference instead, and the numbers differ (see below).

![Ligand RMSD and pose RMSD in the coupled and decoupled windows](figures/structure-ligand-rmsd.png)

**Example** (mean over 100 frames, Å; pose RMSD maximum in brackets):

| Trial | Window | Ligand RMSD | Pose RMSD (max) | Protein | Binding site |
|---|---|---|---|---|---|
| 1 | coupled | 0.30 | 0.73 (1.48) | 1.18 | 1.11 |
| 2 | coupled | 0.24 | 0.79 (1.26) | 1.32 | 1.20 |
| 3 | coupled | 0.29 | 0.85 (2.17) | 1.39 | 1.23 |
| 1 | decoupled | 1.67 | 3.53 (6.24) | 1.24 | 1.47 |
| 2 | decoupled | 1.76 | 3.45 (5.29) | 1.44 | 1.40 |
| 3 | decoupled | 1.71 | 3.28 (5.56) | 1.43 | 1.48 |

The ligand-in-water leg has the ligand RMSD only: 1.3 to 2.1 Å.

**Reading it.** In the coupled window the ligand keeps its shape (0.3 Å) and its place (under
1 Å) in all three trials: a stable pose. In the decoupled window it sits about 3.4 Å from the
reference pose; there it no longer interacts with the protein and only its restraint holds it.

**What misleads.**

- `ligand-rmsd` cannot see a ligand leaving its pose. In the decoupled window it reads 1.7 Å while
  the ligand is 3.5 Å from where it started. Use the pose RMSD for "did it stay bound".
- The reference is the structure production started from, not a crystal or docked pose. A ligand
  that moved during equilibration and then sat still reads as stable.
- Without the reference file the first analysed frame is the reference, and one unusual first frame
  then colours a whole trial. The decoupled pose RMSD of the three trials above reads 5.07, 3.51
  and 2.82 Å that way, against 3.53, 3.45 and 3.28 Å from the reference.
- A flat RMSD shows the run stayed in one state, not that the state is the right one.
- `binding-site-rmsd` has no meaning on a ligand-only leg and is not computed there.

## RMSF

**Question.** Which pocket residues are mobile?

**Preset.** `AnalysisSpec.rmsf()`. Not in the default.

**Definition.** `binding-site-rmsf.csv`, one row per pocket residue:
`segid,resid,resname,n_atoms,rmsf_angstrom`. Every frame is fitted on the protein backbone of the
first analysed frame, each heavy atom's root-mean-square fluctuation about its own mean position
is computed, and a residue's value is the mean over its atoms. The residues are every residue with
an atom within 5 Å of the ligand in the first analysed frame, taken whole.

**Reading it.** Compare windows and trials residue by residue. A residue that is mobile only when
the ligand is decoupled is one the ligand was holding.

**What misleads.** RMSF is about the mean of the frames analysed, so it depends on the time span
the frames cover and usually grows with it; compare only runs analysed the same way. With 100 frames a
single excursion can dominate a residue's value.

## Contacts

**Question.** Which residues hold the ligand, and how much of the time?

**Preset.** `AnalysisSpec.contacts()`, part of the default. Needs the `prolif` extra.

| Output | Content |
|---|---|
| `prolif-contacts.csv` | One row per frame, one column per (ligand, residue, interaction type), true or false. |
| `contact-frequency-summary.csv` | The same collapsed over frames: `ligand, protein, interaction, atoms, n_frames, occupancy_fraction, occupancy_percent, contact_label`. Contacts under `contacts_min_occupancy` (10% of frames) are dropped. |
| `contact-barcode.png` | The most occupied contacts, one row each, one column per frame. |
| `prolif-lignetwork.html` | ProLIF's interaction diagram. |

The interactions are ProLIF's, with its default geometry: a hydrogen bond is a donor and acceptor
within 3.5 Å with a donor-hydrogen-acceptor angle of at least 130°; a hydrophobic contact is two
hydrophobic atoms within 4.5 Å. `HBAcceptor` means the ligand accepts the bond, `HBDonor` that it
donates it.

Every frame is analysed by default (`contacts_step=1`); 100 frames take about 36 s on 4 cores. A
trajectory of more than 2000 analysed frames logs a warning suggesting a stride.

![Contact occupancy in the coupled and decoupled windows](figures/contacts-occupancy.png)

**Example** (trial 1; frames out of 100, counted from `prolif-contacts.csv`):

| Contact | Coupled | Decoupled |
|---|---|---|
| Val93 hydrogen bond, ligand accepts | 90 | 87 |
| Val93 hydrogen bond, ligand donates | 68 | 33 |
| Asp153 hydrophobic | 98 | 5 |
| Arg139 hydrophobic | 58 | 7 |
| Leu142 hydrophobic | 14 | 81 |

Residue numbers are the topology's. Across the three trials the coupled-window Val93 pair is
present in 90 to 97 and 65 to 70 frames.

**Reading it.** The two hydrogen bonds to Val93 anchor this pose and recur in all three trials.
Contacts frequent in one window and rare in the other show the ligand sitting differently once it
is decoupled, in line with the pose RMSD.

**What misleads.**

- "Hydrophobic" is decided atom by atom, not by residue type. Asp153 and Arg139 appear because
  their carbon atoms touch the ligand.
- A contact missing from the summary is not absent: the summary drops anything under 10% of frames.
  Asp153 in the decoupled window is 5 frames, not 0. Use the per-frame table for small values.
- Occupancy is a fraction of analysed frames. With 100 frames, one frame is 1%.
- A contact in the decoupled window is a geometric coincidence, not an interaction.

## Hydrogen bonds

**Question.** Which protein-to-ligand hydrogen bonds are present, frame by frame, with their
geometry?

**Preset.** `AnalysisSpec.hbonds()`, part of the default.

**Definition.** `protein-ligand-hbonds.csv`, one row per bond per frame, with the donor, hydrogen
and acceptor atoms, the donor-acceptor distance and the angle. A bond is a donor and acceptor
within 3.5 Å with an angle of at least 150°, by minimum-image distance. Only bonds in which the
protein donates and the ligand accepts are listed.

**What misleads.**

- Bonds donated by the ligand are not in this table. Use the `HBDonor` rows of the contact table.
- This table and the contact table disagree by design: the same Val93 bond is in 90 frames of the
  contact table (130°) and 66 of this one (150°). Quote one and say which.

## Salt bridges and water bridges

**Preset.** `AnalysisSpec.bridges()`. Not in the default.

### Salt bridges

**Definition.** `protein-ligand-salt-bridges.csv`, one row per charged atom pair per frame within
4 Å (minimum image), with both atoms and the distance. There is no angle criterion.

- On the protein the charged atoms are the side-chain nitrogens of Arg, Lys and doubly protonated
  His (`HIP`) and the carboxylate oxygens of Asp and Glu. Backbone atoms and chain termini are not
  included.
- On the ligand the net charge decides. A ligand with net charge of +0.5 e or more has its
  nitrogens searched against the protein's anionic atoms; one at −0.5 e or less has its oxygens and
  sulfurs searched against the cationic atoms. A ligand in between, neutral or zwitterionic, is not
  searched, and the table is empty. ejm31 is neutral, so its table is empty.

**What misleads.** An empty table for a zwitterion does not mean it forms no salt bridge; pass the
two ligand selections explicitly to search it. Every nitrogen of a cationic ligand is a candidate,
not only the charged one.

### Water bridges

**Definition.** `protein-ligand-water-bridges.csv`, one row per bridging water per frame:
`frame,time_ps,water_index,...,ligand_min_distance_angstrom,protein_min_distance_angstrom`. A
bridging water is a water oxygen within 3.5 Å of any ligand atom and within 3.5 Å of any protein
atom in the same frame, by minimum-image distance.

**Example.** The coupled window of trial 1 has 822 rows in 100 frames, about 8 waters per frame.

**Reading it.** The count per frame says how wet the interface is. A bridge worth naming is the
same `water_index`, or the same position, present in most frames.

**What misleads.** The test is distance only: it does not check that the water donates or accepts
a hydrogen bond on either side, so it counts every water touching both. Waters exchange, so one
persistent site can appear as several `water_index` values.

## Ligand torsions

**Preset.** `AnalysisSpec.dihedrals()`. Not in the default.

**Definition.** `ligand-rotatable-bond-dihedrals.csv`, one row per rotatable bond per frame:
`frame,time_ps,bond_index,bond_label,torsion_label,` the four atom indices and names, and
`angle_deg` in (−180, 180]. One torsion is reported per rotatable bond.

**Reading it.** A histogram of `angle_deg` per bond. One peak: the bond is held. Several peaks in
the ligand-only leg and one in the complex: the pocket selects a conformer.

**What misleads.** Angles wrap at ±180°, so a torsion sitting at 180° looks like two populations at
the edges of a histogram, and its plain mean is meaningless. A symmetric group (a phenyl ring, a
carboxylate) shows flips that change nothing.

## Trial statistics

With `collect=True` (the default) one collector node gathers every per-frame output:

- `scope-trial-summary_<system>.csv`: `env,trial,stage,lambda,metric,frame,time_ps,value`, every
  frame of every trial in one long table.
- `scope-trial-stats_<system>.csv`: per metric and window, the mean of each trial and the spread
  between trials (`trial_spread_range`).

A spread between trials that is as large as the difference between two windows means the
difference is not established. Occupancy tables and the replica-exchange outputs have no frame
axis and are not collected.

## Replica exchange

### What it is for

A free-energy leg runs one simulation per λ window, and every so often neighbouring windows try to swap coordinates. The swaps are there so that a structure sampled at one end of the ladder can reach the other end. The replica-exchange analysis asks one question: **did they?**

It reads only the exchange log (`remd_<system>.log`, written by `pmemd`). It never looks at coordinates, so it runs on every leg that exchanges, including ligand-only and vacuum legs.

Two terms are used throughout.

- A **window** is a fixed λ value. Row *i* of the exchange log is always window *i*.
- A **walker** is one set of coordinates. It starts in a window and moves to a neighbour each time a swap is accepted. Walker *k* is the one that started in window *k*.

Everything below is indexed by **exchange attempt**, not by trajectory frame. Each pair of neighbours is tried on every second attempt.

### Requesting it

```python
from amberscope.injection import AnalysisSpec, inject_analysis, exchange_trials

result = inject_analysis(flow, AnalysisSpec.rem(), select=exchange_trials, collect=False, report=False)
```

| Setting | Default | Meaning |
|---|---|---|
| `select=exchange_trials` | required | Only runs that exchange write a log. Without it, nodes are built for runs that have none. |
| `AnalysisSpec(rem_exchange_interval=...)` | `1.0` | Time per attempt. At 1.0 every rate is "per attempt". Set it to the picoseconds between attempts to get rates per picosecond. |
| `AnalysisSpec(rem_blocks=...)` | `2` | Number of blocks in the convergence table. |

- **Not in the default preset.** `AnalysisSpec.default()` does not include it; add it with `AnalysisSpec.default() | AnalysisSpec.rem()`.
- **No extra packages.**
- **Not in the trial table.** These outputs are per run, not per frame, so the trial collector skips them.
- **One set per run.** Eleven nodes per exchanging run, whatever `states=` is.

### The four example runs

All four are TYK2 ligand ejm31. The first pair is the same calculation with two ladders; the second pair is two legs of one calculation.

| Run | Windows | Attempts | Time between attempts | Mean pair acceptance | Lowest pair | End-to-end traversals | Round trips |
|---|---|---|---|---|---|---|---|
| ASFE, ligand in water, 12 windows | 12 | 25,000 | 0.4 ps | 0.15 | **0.00** | 0 | 0 |
| ASFE, ligand in water, 24 windows | 24 | 25,000 | 0.4 ps | 0.37 | 0.31 | 206 | 97 |
| ABFE, ligand in water | 36 | 20,000 | 0.5 ps | 0.56 | 0.46 | 102 | 40 |
| ABFE, complex | 36 | 20,000 | 0.5 ps | 0.49 | 0.42 | 8 | 1 |

Two lessons are already visible in this table.

1. **A mean acceptance hides a sealed pair.** The 12-window ladder averages 0.15, which looks merely low. One pair never accepted in 12,500 tries, so the ladder is two separate halves.
2. **Good acceptance does not mean good mixing.** The two ABFE legs have nearly the same acceptance (0.56 and 0.49, no pair below 0.42). One completes 102 traversals, the other 8.

### The outputs, one by one

File names carry the system name: `scope-rem-<table>_<system>.csv`.

#### 1. Walker paths: `scope-rem-walker-trajectory`, `scope-rem-acceptance-matrix`

**Question.** Where was each walker after each attempt, and which attempts were accepted?

**Definition.** The log is replayed: every accepted swap between windows *i* and *i*+1 exchanges the two walkers sitting there. One row per attempt (row 0 is the start), one column per walker, each cell the window that walker occupies. The acceptance matrix has the same shape by window: 1 accepted, 0 rejected, blank when that window was not paired on that attempt.

```
exchange,walker_1,walker_2,walker_3,...
0,1,2,3,...
1,1,3,2,...
```

![Walker paths in the 12- and 24-window ASFE runs](figures/rem-walker-paths.png)

**Reading it.** In the 24-window run the walker shown covers the whole ladder several times. In the 12-window run walker 6 never rises above window 6.

**What misleads.** A busy-looking path is not a mixing path. Walker 6 on the left swaps constantly. Look at the range it covers.

#### 2. Pair acceptance and crossings: `scope-rem-exchange-flux`

**Question.** How often does each neighbouring pair swap?

**Columns.**

| Column | Meaning |
|---|---|
| `window` | Window *i*; the row describes the pair *i*, *i*+1. The last window has no upward pair. |
| `up_crossings_count`, `down_crossings_count` | Accepted swaps at this pair, counted as a walker going up and as a walker going down. |
| `gross_flux_per_attempt` | **The pair's acceptance**: accepted swaps divided by the times the pair was tried. |
| `k_up_per_attempt`, `k_down_per_attempt` | Chance per attempt that the walker in this window moves up or down. Each is half the pair acceptance, because a pair is tried every second attempt. |
| `residence_count` | Attempts with a walker in this window. Always the number of attempts. |
| `net_flux_per_attempt` | Up minus down. Always 0. |

```
window,residence_count,k_up_per_attempt,k_down_per_attempt,up_crossings_count,down_crossings_count,net_flux_per_attempt,gross_flux_per_attempt
1,25000,0.168520,,4213,4213,0.000000,0.337040
```

![Pair acceptance in the 12- and 24-window ASFE runs](figures/rem-pair-acceptance.png)

**Reading it.** Look for the lowest bar, not the average. The 12-window ladder has one pair at zero. The 24-window ladder is flat near 0.35.

**What misleads.**

- `net_flux_per_attempt` and `residence_count` carry no information. Every window holds exactly one walker at all times, so each upward swap is also a downward swap. They are constant by construction.
- The engine's own "success rate" column in the log agrees with `gross_flux_per_attempt` to the two decimals it prints.
- A rule of thumb often quoted is to keep every pair above about 0.2. It has no single source and it is not sufficient: see the ABFE complex below.

#### 3. Round trips and traversals: `scope-rem-round-trip`, `scope-rem-traversal-time`

**Question.** How many times did a walker actually cross the whole ladder?

**Definitions.**

- A **traversal** is complete when a walker touches one end window having last touched the other end.
- A **round trip** is two traversals by the same walker: there and back.
- A **traversal time** is the number of attempts between one traversal's completion and the next one's by the same walker. It includes the time spent lingering near the end the walker had just reached.

```
window,traversals_count,round_trips_count        traversal_index,traversal_time_attempt
1,8,4                                            0,2144.000000
2,8,4                                            1,1940.000000
```

`window` here is the window the walker started in.

**Reading it.** This is the headline number. 97 round trips in the 24-window ASFE run means the two ends exchanged structures about a hundred times. Zero in the 12-window run means the exchange never connected the two ends; it still mixed windows 1 to 6 among themselves, and 7 to 12 among themselves. One in the ABFE complex means that walkers there move a long way along the ladder (see the displacement below) but almost never cross it end to end.

**What misleads.**

- The traversal-time table has fewer rows than there are traversals. Times run from completion to completion, so a walker's first traversal is not timed, although it could be timed from the walker's first touch of an end. Each walker that completes any traversal contributes one fewer row (182 rows for 206 traversals, 24 walkers).
- Round trips are counted per walker and then added. Two walkers with one traversal each have made no round trip.
- There is no agreed minimum. More is better; a handful or none means the end states were not connected.

#### 4. Replica flow: `scope-rem-replica-flow`

**Question.** Where on the ladder do walkers get stuck?

**Definition.** Each walker is labelled by the end it touched most recently: "up" after window 1, "down" after the last window. For each window, `f_up_fraction` is the share of labelled time in which its occupant was an "up" walker. It is 1 in window 1 and 0 in the last window. If walkers diffuse evenly it falls in a straight line between them (Katzgraber, Trebst, Huse and Troyer, *J. Stat. Mech.* 2006, P03018).

| Column | Meaning |
|---|---|
| `f_up_fraction` | As above. |
| `n_up_count`, `n_down_count` | Attempts with an "up" or "down" walker in the window. |
| `f_drop_fraction` | Fall in `f_up` from this window to the next. A large fall marks a bottleneck. |
| `up_current_per_attempt` | Net rate at which "up" walkers pass this pair. |
| `diffusivity` | Relative ease of passing this pair, proportional to 1 / drop, scaled to mean 1. |
| `optimal_density` | Suggested relative number of windows near this pair, proportional to √drop, scaled to mean 1. Above 1: add windows here. |

![Up-moving fraction in the 12- and 24-window ASFE runs](figures/rem-up-fraction.png)

**Reading it.** A steep step is a bottleneck. In the 12-window run the whole fall from 1 to 0 happens between windows 6 and 7. In the 24-window run the curve follows the straight line with a mild steepening near windows 9 to 14, which is where a few more windows would help most.

**What misleads.**

- A flat stretch is not the problem; the steep step next to it is.
- `diffusivity` and `optimal_density` are blank wherever `f_up` does not fall. That happens when too few walkers have crossed for the profile to be trusted (the 12-window run has ten such pairs; the ABFE complex has one). Treat the whole density suggestion as unreliable in such a run.
- A walker that has touched neither end yet is unlabelled and not counted. In the ABFE complex 15% of all walker-time is unlabelled, which is itself a sign of slow mixing.

#### 5. Displacement: `scope-rem-diffusion`

**Question.** How far do walkers get from where they started?

**Definition.** For each walker and each attempt, the squared distance in windows from its starting window. Long table, one row per (walker, attempt): `start_window,exchange,squared_displacement`. Averaging over walkers gives the mean squared displacement. If every walker is equally likely to be anywhere, that average is (N² − 1) / 6 for N windows.

![Mean squared displacement in the two ABFE legs](figures/rem-displacement.png)

**Reading it.** The ligand-in-water leg reaches the fully mixed value (216 for 36 windows) after roughly 5,000 to 10,000 attempts and then fluctuates around it. The complex leg rises more slowly and levels off near 150 over the second half of the run, well below 216.

**What misleads.** The table is large: 36 windows × 20,001 rows is 14 MB. The curve is noisy at late times because it is an average over only N walkers.

#### 6. Occupancy: `scope-rem-occupancy`

**Question.** Which windows did each walker visit, and for how long?

**Definition.** `start_window,window,occupancy_fraction`: the fraction of the run that the walker from `start_window` spent in `window`. Each walker's row sums to 1. Even mixing gives 1/N everywhere.

![Occupancy in the 12- and 24-window ASFE runs](figures/rem-occupancy.png)

Colour is the time spent in a window divided by an even share of the whole ladder (1/N). In the 12-window run each walker is confined to six windows, so a value of 2 there is an even share of half the ladder.

**Reading it.** Even colour means every walker saw every window. The 12-window run shows two blocks: walkers from windows 1 to 6 never appear in windows 7 to 12.

#### 7. Convergence: `scope-rem-convergence`

**Question.** Does the picture change between the first and second half of the run?

**Definition.** The run is cut into `rem_blocks` equal parts and the replica flow is recomputed in each: `block_index,window,f_up_fraction,traversals_count,round_trips_count`. The two counts are block totals, repeated on every row of the block.

| Run | Block 0 | Block 1 |
|---|---|---|
| ASFE, 24 windows | 106 traversals, 47 round trips | 99 traversals, 44 round trips |
| ABFE, complex | 2 traversals, 0 round trips | 3 traversals, 1 round trip |

**Reading it.** Similar `f_up` curves and similar counts in both blocks mean the mixing is steady.

**What misleads.** Labels restart in each block, so walkers are unlabelled until they touch an end again. Block counts therefore add up to slightly less than the whole-run count (205 against 206), and round trips to less again, because a round trip that straddles the cut is lost.

#### 8. Per-walker tables: `scope-rem-exchange-acceptance`, `scope-rem-walker-drift`

**Question.** Does one particular walker behave differently from the rest?

- `scope-rem-exchange-acceptance`: `walker,window,attempts_count,acceptance_fraction`. For each walker, the acceptance it experienced while in each window.
- `scope-rem-walker-drift`: `walker,window,k_up_per_attempt,k_down_per_attempt,drift_per_attempt,residence_count`. Chance per attempt that this walker moved up or down while in this window, and the difference.

**Reading it.** If the walkers are equivalent, every walker shows the same acceptance in a given window. A walker whose acceptance at a window is far below the others carries a structure that does not fit there: for example a ligand pose that only one walker holds.

**What misleads.** Each cell rests on few attempts (a walker spends about 1/N of the run in each window), so these tables are noisy. Use them to explain a problem found elsewhere, not to find one.

#### 9. Summary and report: `scope-rem-summary` (JSON), `scope-rem-report` (HTML)

The JSON collects the headline values: `n_windows`, `n_exchanges`, `acceptance.mean`, `traversals`, `traversal_rate`, `round_trips`, `round_trip_rate`, `traversal_time` (count, mean, median), `replica_flow.bottleneck_boundary` (the pair with the steepest fall), `replica_flow.labeled_fraction`, and the per-window arrays. The HTML report draws the tables above as interactive figures.

### Reading a run in three steps

1. **Round trips.** Open the summary. If `round_trips` is zero, the ladder never connected its ends: do not rely on exchange for anything. A handful is a warning, not a verdict, since there is no agreed minimum; look at the next two steps.
2. **Where.** Look at the pair acceptance and `f_up`. A pair near zero, or a steep step in `f_up`, names the place. More windows there is the usual fix: going from 12 to 24 windows turned zero round trips into 97.
3. **If acceptance is fine but round trips are few** (the ABFE complex): neighbouring windows overlap well, so the overlap is not what holds walkers back. A likely cause is something slow in the system that has to change before a walker can move on. These tables cannot show that; it would need a structural coordinate that tracks the stuck walkers. If that is the cause, adding windows is unlikely to help. The displacement curve and the per-walker tables are where to start.
