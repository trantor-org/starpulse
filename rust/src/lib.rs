//! The Clusters layout's inner loop: one group of cells cut out of its parent polygon as a power diagram, each cell's
//! area following its weight. Python walks the tree and calls `tile` once per group (`starpulse.views.model.treemap`).
//!
//! A round follows Nocaj and Brandes, "Computing Voronoi Treemaps: Faster, Simpler, and Resolution-independent": each
//! site moves to its cell's centre and the diagram is drawn again before the weights adapt to the areas at the new
//! sites. The weights adapt by one Newton step: the area of a cell grows with its own weight and shrinks with a
//! neighbour's by the shared edge's length over twice the sites' distance, so the step solves that Laplacian for the
//! area each cell misses, by conjugate gradients. Cells meet their areas in a few rounds where a per-cell correction
//! needs dozens, because an error spreads across a large group in one step instead of one neighbour a round.

use pyo3::prelude::*;

type Point = (f64, f64);

/// The largest share of its target area a cell may miss by, and the most rounds spent getting there.
const TOLERANCE: f64 = 0.03;
const ROUNDS: usize = 80;
/// The share of its target area a cell may miss by and leave its site where it is.
const SETTLED: f64 = 0.2;
/// How far apart in weight two sites may stand, as a share of their squared distance: a site stays inside its cell.
const REACH: f64 = 0.98;
/// The plastic number, the R2 sequence's base.
const PLASTIC: f64 = 1.324_717_957_244_746;

/// A power diagram of sites in a convex parent: each cell, the neighbours whose bisectors bound it with the
/// coefficient `length / (2 * distance)`, and every site that cut the cell while it was drawn.
struct Diagram {
    cells: Vec<Vec<Point>>,
    edges: Vec<Vec<(usize, f64)>>,
    near: Vec<Vec<usize>>,
}

/// The convex `parent` cut into one convex cell per weight, each of an area near its share of the parent's.
#[pyfunction]
fn tile(parent: Vec<Point>, weights: Vec<f64>) -> Vec<Vec<Point>> {
    let n = weights.len();
    // A cell that vanished in its own group (a round cap reached with a cell still empty) holds nothing to cut.
    if parent.len() < 3 {
        return vec![Vec::new(); n];
    }
    if n < 2 {
        return vec![parent; n];
    }
    let full = area(&parent);
    let total: f64 = weights.iter().sum();
    let targets: Vec<f64> = weights
        .into_iter()
        .map(|weight| full * weight / total)
        .collect();
    let mut sites = spread(&parent, n);
    let mut power = vec![0.0; n];
    let mut drawn = diagram(&parent, &sites, &power, None);
    let mut last = f64::INFINITY;
    for _ in 0..ROUNDS {
        let worst = drawn
            .cells
            .iter()
            .zip(&targets)
            .map(|(cell, target)| (area(cell) - target).abs() / target)
            .fold(0.0, f64::max);
        if worst <= TOLERANCE {
            break;
        }
        // Close to the areas, the weights alone finish in a step or two; the sites move again only if they stall.
        if worst > SETTLED || worst > 0.5 * last {
            for (site, cell) in sites.iter_mut().zip(&drawn.cells) {
                if area(cell) > 0.0 {
                    *site = centre(cell);
                }
            }
            cap(&mut power, &sites, &drawn.near);
            drawn = diagram(&parent, &sites, &power, Some(&drawn.edges));
        }
        last = worst;
        let missing: Vec<f64> = drawn
            .cells
            .iter()
            .zip(&targets)
            .map(|(cell, target)| target - area(cell))
            .collect();
        let step = solve(&drawn.edges, &missing);
        let top = power.iter().copied().fold(f64::MIN, f64::max);
        for (n, cell) in drawn.cells.iter().enumerate() {
            power[n] = if cell.is_empty() {
                top
            } else {
                power[n] + step[n]
            };
        }
        cap(&mut power, &sites, &drawn.near);
        drawn = diagram(&parent, &sites, &power, Some(&drawn.edges));
    }
    drawn.cells
}

/// `count` sites spread evenly over the convex `parent`: the R2 low-discrepancy sequence, its first coordinate picking
/// a triangle of the fan from the first corner by area and both placing the site uniformly inside it.
fn spread(parent: &[Point], count: usize) -> Vec<Point> {
    let corner = parent[0];
    let fan: Vec<(Point, Point, f64)> = parent[1..]
        .windows(2)
        .map(|side| (side[0], side[1], area(&[corner, side[0], side[1]])))
        .collect();
    let full: f64 = fan.iter().map(|&(_, _, size)| size).sum();
    (0_u32..)
        .take(count)
        .map(|k| {
            let u = (0.5 + f64::from(k) / PLASTIC).fract();
            let v = (0.5 + f64::from(k) / (PLASTIC * PLASTIC)).fract();
            let mut left = u * full;
            let &(from, to, size) = fan
                .iter()
                .find(|&&(_, _, size)| {
                    let inside = left <= size;
                    if !inside {
                        left -= size;
                    }
                    inside
                })
                .unwrap_or(&fan[fan.len() - 1]);
            let root = (left / size).clamp(0.0, 1.0).sqrt();
            let (at_corner, at_from, at_to) = (1.0 - root, root * (1.0 - v), root * v);
            (
                at_corner * corner.0 + at_from * from.0 + at_to * to.0,
                at_corner * corner.1 + at_from * from.1 + at_to * to.1,
            )
        })
        .collect()
}

/// The power diagram of `sites` in `parent`. A cell is cut first by the neighbours it had in `before`, which
/// leaves it close to its final shape, and then by any other site whose bisector reaches its farthest corner.
fn diagram(
    parent: &[Point],
    sites: &[Point],
    power: &[f64],
    before: Option<&[Vec<(usize, f64)>]>,
) -> Diagram {
    let n = sites.len();
    let mut drawn = Diagram {
        cells: Vec::with_capacity(n),
        edges: Vec::with_capacity(n),
        near: Vec::with_capacity(n),
    };
    let mut spare = (Vec::new(), Vec::new());
    let mut order = Vec::with_capacity(2 * n);
    let mut seen = vec![usize::MAX; n];
    for (own, &(x, y)) in sites.iter().enumerate() {
        let mut cell = parent.to_vec();
        let mut tags = vec![usize::MAX; parent.len()];
        let far = |cell: &[Point]| {
            cell.iter()
                .map(|&corner| apart(corner, (x, y)))
                .fold(0.0, f64::max)
                .sqrt()
        };
        let mut reach = far(&cell);
        order.clear();
        if let Some(before) = before {
            order.extend(before[own].iter().map(|&(other, _)| other).chain(0..n));
        } else {
            let mut nearest: Vec<(f64, usize)> = (0..n)
                .map(|other| (apart(sites[own], sites[other]), other))
                .collect();
            nearest.sort_unstable_by(|one, other| one.0.total_cmp(&other.0));
            order.extend(nearest.into_iter().map(|(_, other)| other));
        }
        seen[own] = own;
        let mut met: Vec<(usize, f64)> = Vec::new();
        for &other in &order {
            if seen[other] == own {
                continue;
            }
            seen[other] = own;
            let (sx, sy) = sites[other];
            let distance = apart(sites[own], sites[other]);
            // The bisector lies past the cell's farthest corner: `(distance + lead) / (2 * sqrt(distance)) > reach`, squared.
            let lead = distance + power[own] - power[other];
            if lead > 0.0 && lead * lead > 4.0 * reach * reach * distance {
                continue;
            }
            met.push((other, distance));
            let line = (
                2.0 * (sx - x),
                2.0 * (sy - y),
                sx * sx + sy * sy - x * x - y * y + power[own] - power[other],
            );
            if clip(&mut cell, &mut tags, &mut spare, line, other) {
                if cell.is_empty() {
                    break;
                }
                reach = far(&cell);
            }
        }
        let mut edges = Vec::new();
        for (k, (a, b)) in ring(&cell).enumerate() {
            if let Some(&(other, distance)) = met.iter().find(|&&(seen, _)| seen == tags[k]) {
                edges.push((
                    other,
                    (b.0 - a.0).hypot(b.1 - a.1) / (2.0 * distance.sqrt()),
                ));
            }
        }
        drawn.cells.push(cell);
        drawn.edges.push(edges);
        drawn
            .near
            .push(met.into_iter().map(|(other, _)| other).collect());
    }
    drawn
}

/// Cut `cell` to `a * x + b * y <= c` for `line` (a, b, c); the new edge is tagged `tag`, the parent's own edges
/// `usize::MAX`. False when the line misses the cell.
fn clip(
    cell: &mut Vec<Point>,
    tags: &mut Vec<usize>,
    spare: &mut (Vec<Point>, Vec<usize>),
    (a, b, c): (f64, f64, f64),
    tag: usize,
) -> bool {
    if cell.iter().all(|&(x, y)| a * x + b * y <= c) {
        return false;
    }
    let (kept, marks) = spare;
    kept.clear();
    marks.clear();
    for (k, (here, there)) in ring(cell).enumerate() {
        let (ours, theirs) = (a * here.0 + b * here.1 - c, a * there.0 + b * there.1 - c);
        if ours <= 0.0 {
            kept.push(here);
            marks.push(tags[k]);
        }
        if (ours <= 0.0) != (theirs <= 0.0) {
            let at = ours / (ours - theirs);
            kept.push((
                here.0 + at * (there.0 - here.0),
                here.1 + at * (there.1 - here.1),
            ));
            marks.push(if ours <= 0.0 { tag } else { tags[k] });
        }
    }
    if kept.len() > 2 {
        std::mem::swap(cell, kept);
        std::mem::swap(tags, marks);
    } else {
        cell.clear();
        tags.clear();
    }
    true
}

/// Lower each weight until no site stands more than `REACH` of its squared distance above a neighbour, so a site
/// stays inside its own cell. `near` holds the neighbours of the diagram before the sites moved, so a site that came
/// close since can still swallow a cell: `tile` raises such a cell's weight to the top again.
fn cap(power: &mut [f64], sites: &[Point], near: &[Vec<usize>]) {
    for _ in 0..power.len() {
        let mut lowered = false;
        for (own, others) in near.iter().enumerate() {
            for &other in others {
                let ceiling = power[other] + REACH * apart(sites[own], sites[other]);
                if power[own] > ceiling {
                    power[own] = ceiling;
                    lowered = true;
                }
            }
        }
        if !lowered {
            break;
        }
    }
}

/// The weight change that gives each cell the area it is `missing`: conjugate gradients on the diagram's
/// Laplacian, its coefficients averaged over the two sides of each edge.
fn solve(edges: &[Vec<(usize, f64)>], missing: &[f64]) -> Vec<f64> {
    let n = missing.len();
    let links: Vec<Vec<(usize, f64)>> = edges
        .iter()
        .enumerate()
        .map(|(own, mine)| {
            mine.iter()
                .map(|&(other, rate)| {
                    let back = edges[other]
                        .iter()
                        .find(|&&(seen, _)| seen == own)
                        .map_or(rate, |&(_, back)| back);
                    (other, f64::midpoint(rate, back))
                })
                .collect()
        })
        .collect();
    let times = |x: &[f64], out: &mut [f64]| {
        for (own, mine) in links.iter().enumerate() {
            out[own] = mine
                .iter()
                .map(|&(other, rate)| rate * (x[own] - x[other]))
                .sum();
        }
    };
    let count = u32::try_from(n).expect("a group has fewer than u32::MAX cells");
    let mean = missing.iter().sum::<f64>() / f64::from(count);
    let mut residual: Vec<f64> = missing.iter().map(|value| value - mean).collect();
    let mut x = vec![0.0; n];
    let mut direction = residual.clone();
    let mut image = vec![0.0; n];
    let mut size = dot(&residual, &residual);
    let enough = size * 1e-8;
    for _ in 0..4 * n {
        if size <= enough {
            break;
        }
        times(&direction, &mut image);
        let curve = dot(&direction, &image);
        if curve <= 0.0 {
            break;
        }
        let step = size / curve;
        for k in 0..n {
            x[k] += step * direction[k];
            residual[k] -= step * image[k];
        }
        let next = dot(&residual, &residual);
        for k in 0..n {
            direction[k] = residual[k] + next / size * direction[k];
        }
        size = next;
    }
    x
}

fn dot(one: &[f64], other: &[f64]) -> f64 {
    one.iter().zip(other).map(|(a, b)| a * b).sum()
}

fn ring(cell: &[Point]) -> impl Iterator<Item = (Point, Point)> + '_ {
    cell.iter()
        .copied()
        .zip(cell.iter().copied().cycle().skip(1))
}

fn apart(one: Point, other: Point) -> f64 {
    (one.0 - other.0).powi(2) + (one.1 - other.1).powi(2)
}

fn area(cell: &[Point]) -> f64 {
    ring(cell)
        .map(|(a, b)| a.0 * b.1 - b.0 * a.1)
        .sum::<f64>()
        .abs()
        / 2.0
}

fn centre(cell: &[Point]) -> Point {
    let (mut twice, mut x, mut y) = (0.0, 0.0, 0.0);
    for (a, b) in ring(cell) {
        let cross = a.0 * b.1 - b.0 * a.1;
        twice += cross;
        x += (a.0 + b.0) * cross;
        y += (a.1 + b.1) * cross;
    }
    (x / (3.0 * twice), y / (3.0 * twice))
}

#[pymodule(name = "_starpulse_layout", gil_used = false)]
fn starpulse_layout(module: &Bound<'_, PyModule>) -> PyResult<()> {
    module.add_function(wrap_pyfunction!(tile, module)?)
}
