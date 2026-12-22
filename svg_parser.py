import math

import inkex

# Elements whose geometry we can turn into toolpaths (missing names are skipped on older inkex)
_SHAPE_NAMES = ("PathElement", "Rectangle", "Circle", "Ellipse", "Line", "Polyline", "Polygon")
_SHAPES = tuple(getattr(inkex, n) for n in _SHAPE_NAMES if hasattr(inkex, n))


class SVGParser:
    """Reads the selected SVG shapes and returns (cut_paths, score_paths) in mm.

    Stroke color decides the operation: black = cut, red = score.
    """

    STITCH_TOLERANCE = 0.3  # mm
    FLATNESS = 0.1          # mm, curve/arc flattening tolerance

    def __init__(self, svg_document):
        self.svg = svg_document
        self.scale = self.svg.unittouu('1mm')  # user units per mm

    # ------------------------------------------------------------------ public
    def get_paths_by_color(self):
        cut_subpaths = []
        score_subpaths = []

        for element in self._selected_shapes():
            kind = self._classify(element)
            if kind is None:
                continue
            subpaths = self._extract_path_data(element, self.FLATNESS)
            if subpaths:
                (cut_subpaths if kind == "cut" else score_subpaths).extend(subpaths)

        cut = self._order_chains(self._stitch(cut_subpaths, self.STITCH_TOLERANCE))
        score = self._order_chains(self._stitch(score_subpaths, self.STITCH_TOLERANCE))
        return [cut], [score]

    # --------------------------------------------------------------- selection
    def _selected_shapes(self):
        """Selected shapes plus everything inside selected groups, each once."""
        seen, seen_ids = [], set()
        for selected in self.svg.selection.get():
            candidates = [selected]
            try:
                candidates += list(selected.descendants())
            except Exception:
                pass
            for el in candidates:
                if id(el) in seen_ids:
                    continue
                seen_ids.add(id(el))
                seen.append(el)
        return [el for el in seen if isinstance(el, _SHAPES)]

    def _classify(self, element):
        """'cut' for black strokes, 'score' for red strokes, None otherwise."""
        try:
            style = element.specified_style()
        except Exception:
            style = element.style
        stroke = style.get('stroke')
        if not stroke or str(stroke).strip() == 'none':
            return None
        try:
            color = inkex.Color(str(stroke))
            try:
                color = color.to_rgb()
            except Exception:
                pass
            r, g, b = [float(c) for c in list(color)[:3]]
        except Exception:
            return None  # gradients, currentColor, unparsable values
        if r < 20 and g < 20 and b < 20:
            return "cut"
        if r > 200 and g < 50 and b < 50:
            return "score"
        return None

    # --------------------------------------------------------------- stitching
    def _stitch(self, subpaths, tolerance):
        """Greedily chains subpaths whose endpoints touch (within tolerance), reversing as needed.

        Endpoints are bucketed in a grid so each lookup only inspects nearby points (fast on
        drawings with thousands of segments).
        """
        subpaths = [s for s in subpaths if len(s) >= 2]
        order = sorted(range(len(subpaths)), key=lambda i: -len(subpaths[i]))
        used = [False] * len(subpaths)
        cell = max(tolerance, 1e-6)
        grid = {}

        def key(pt):
            return (int(math.floor(pt[0] / cell)), int(math.floor(pt[1] / cell)))

        for i, sub in enumerate(subpaths):
            grid.setdefault(key(sub[0]), []).append((i, False))   # (index, touches at its end?)
            grid.setdefault(key(sub[-1]), []).append((i, True))

        def nearest(end):
            kx, ky = key(end)
            best = None
            for dx in (-1, 0, 1):
                for dy in (-1, 0, 1):
                    for i, at_end in grid.get((kx + dx, ky + dy), ()):
                        if used[i]:
                            continue
                        pt = subpaths[i][-1] if at_end else subpaths[i][0]
                        d = math.hypot(pt[0] - end[0], pt[1] - end[1])
                        if d < tolerance and (best is None or d < best[0]):
                            best = (d, i, at_end)
            return best

        chains = []
        for start in order:
            if used[start]:
                continue
            used[start] = True
            chain = list(subpaths[start])
            while True:
                best = nearest(chain[-1])
                if best is None:
                    break
                _, i, reverse = best
                used[i] = True
                nxt = subpaths[i][::-1] if reverse else subpaths[i]
                end = chain[-1]
                if math.hypot(nxt[0][0] - end[0], nxt[0][1] - end[1]) < 1e-6:
                    chain.extend(nxt[1:])
                else:
                    chain.extend(nxt)
            chains.append(chain)
        return chains

    @staticmethod
    def _order_chains(chains):
        """Orders chains nearest-first (reversing where it helps) to cut down on travel moves."""
        remaining = list(chains)
        ordered = []
        pos = (0.0, 0.0)
        while remaining:
            best = None
            for i, c in enumerate(remaining):
                for d, rev in ((math.hypot(c[0][0] - pos[0], c[0][1] - pos[1]), False),
                               (math.hypot(c[-1][0] - pos[0], c[-1][1] - pos[1]), True)):
                    if best is None or d < best[0]:
                        best = (d, i, rev)
            _, i, rev = best
            chain = remaining.pop(i)
            if rev:
                chain = chain[::-1]
            ordered.append(chain)
            pos = chain[-1]
        return ordered

    # ---------------------------------------------------------------- flattening
    def _flatten_cubic_bezier(self, p0, p1, p2, p3, flatness=0.1):
        def dist2(a, b):
            return (a[0] - b[0]) ** 2 + (a[1] - b[1]) ** 2

        def point_line_dist2(p, a, b):
            if a == b:
                return dist2(p, a)
            t = ((p[0] - a[0]) * (b[0] - a[0]) + (p[1] - a[1]) * (b[1] - a[1])) / dist2(b, a)
            t = max(0, min(1, t))
            proj = (a[0] + t * (b[0] - a[0]), a[1] + t * (b[1] - a[1]))
            return dist2(p, proj)

        def recursive(p0, p1, p2, p3, depth=0):
            d1 = point_line_dist2(p1, p0, p3)
            d2 = point_line_dist2(p2, p0, p3)
            if max(d1, d2) < flatness ** 2 or depth > 16:
                return [p0, p3]
            p01 = ((p0[0] + p1[0]) / 2, (p0[1] + p1[1]) / 2)
            p12 = ((p1[0] + p2[0]) / 2, (p1[1] + p2[1]) / 2)
            p23 = ((p2[0] + p3[0]) / 2, (p2[1] + p3[1]) / 2)
            p012 = ((p01[0] + p12[0]) / 2, (p01[1] + p12[1]) / 2)
            p123 = ((p12[0] + p23[0]) / 2, (p12[1] + p23[1]) / 2)
            p0123 = ((p012[0] + p123[0]) / 2, (p012[1] + p123[1]) / 2)
            left = recursive(p0, p01, p012, p0123, depth + 1)
            right = recursive(p0123, p123, p23, p3, depth + 1)
            return left[:-1] + right

        return recursive(p0, p1, p2, p3)

    def _flatten_quadratic_bezier(self, p0, p1, p2, flatness=0.1):
        c1 = (p0[0] + 2 / 3 * (p1[0] - p0[0]), p0[1] + 2 / 3 * (p1[1] - p0[1]))
        c2 = (p2[0] + 2 / 3 * (p1[0] - p2[0]), p2[1] + 2 / 3 * (p1[1] - p2[1]))
        return self._flatten_cubic_bezier(p0, c1, c2, p2, flatness)

    def _flatten_arc(self, p0, rx, ry, phi_deg, large, sweep, p1, flatness=0.1):
        """SVG endpoint arc -> polyline (W3C implementation notes F.6.5). Points are in mm."""
        x1, y1 = p0
        x2, y2 = p1
        rx, ry = abs(rx), abs(ry)
        if (x1 == x2 and y1 == y2) or rx < 1e-9 or ry < 1e-9:
            return [p0, p1]

        phi = math.radians(phi_deg % 360)
        cp, sp = math.cos(phi), math.sin(phi)
        dx, dy = (x1 - x2) / 2.0, (y1 - y2) / 2.0
        x1p = cp * dx + sp * dy
        y1p = -sp * dx + cp * dy

        lam = (x1p ** 2) / (rx ** 2) + (y1p ** 2) / (ry ** 2)
        if lam > 1:
            s = math.sqrt(lam)
            rx *= s
            ry *= s

        num = rx * rx * ry * ry - rx * rx * y1p * y1p - ry * ry * x1p * x1p
        den = rx * rx * y1p * y1p + ry * ry * x1p * x1p
        coef = math.sqrt(max(0.0, num / den)) if den else 0.0
        if bool(large) == bool(sweep):
            coef = -coef
        cxp = coef * rx * y1p / ry
        cyp = -coef * ry * x1p / rx
        cx = cp * cxp - sp * cyp + (x1 + x2) / 2
        cy = sp * cxp + cp * cyp + (y1 + y2) / 2

        def angle(ux, uy, vx, vy):
            return math.atan2(ux * vy - uy * vx, ux * vx + uy * vy)

        ux, uy = (x1p - cxp) / rx, (y1p - cyp) / ry
        vx, vy = (-x1p - cxp) / rx, (-y1p - cyp) / ry
        theta1 = angle(1, 0, ux, uy)
        dtheta = angle(ux, uy, vx, vy)
        if not sweep and dtheta > 0:
            dtheta -= 2 * math.pi
        elif sweep and dtheta < 0:
            dtheta += 2 * math.pi

        r = max(rx, ry)
        step = 2 * math.acos(max(-1.0, min(1.0, 1 - flatness / r))) if flatness < r else math.pi / 2
        n = max(2, int(math.ceil(abs(dtheta) / max(step, 1e-3))))
        pts = [p0]
        for i in range(1, n + 1):
            t = theta1 + dtheta * i / n
            ct, st = math.cos(t), math.sin(t)
            pts.append((cx + rx * cp * ct - ry * sp * st,
                        cy + rx * sp * ct + ry * cp * st))
        pts[-1] = p1
        return pts

    # ------------------------------------------------------------- path -> mm
    def _extract_path_data(self, element, flatness=0.1):
        transform = element.composed_transform()
        if transform is None:
            transform = inkex.Transform()

        raw = element.path if hasattr(element, "path") else element.get_path()
        path = raw.to_absolute().transform(transform)
        arr = path.to_arrays()
        s = self.scale

        subpaths = []
        current = []
        last = (0.0, 0.0)
        last_ctrl = None

        for cmd, params in arr:
            if cmd == 'M':
                if current:
                    subpaths.append(current)
                last = (params[0] / s, params[1] / s)
                current = [last]
                last_ctrl = None
            elif cmd == 'L':
                last = (params[0] / s, params[1] / s)
                current.append(last)
                last_ctrl = None
            elif cmd == 'H':
                last = (params[0] / s, last[1])
                current.append(last)
                last_ctrl = None
            elif cmd == 'V':
                last = (last[0], params[0] / s)
                current.append(last)
                last_ctrl = None
            elif cmd == 'C':
                p1 = (params[0] / s, params[1] / s)
                p2 = (params[2] / s, params[3] / s)
                p3 = (params[4] / s, params[5] / s)
                current.extend(self._flatten_cubic_bezier(last, p1, p2, p3, flatness)[1:])
                last, last_ctrl = p3, p2
            elif cmd == 'S':
                p1 = (2 * last[0] - last_ctrl[0], 2 * last[1] - last_ctrl[1]) if last_ctrl else last
                p2 = (params[0] / s, params[1] / s)
                p3 = (params[2] / s, params[3] / s)
                current.extend(self._flatten_cubic_bezier(last, p1, p2, p3, flatness)[1:])
                last, last_ctrl = p3, p2
            elif cmd == 'Q':
                p1 = (params[0] / s, params[1] / s)
                p2 = (params[2] / s, params[3] / s)
                current.extend(self._flatten_quadratic_bezier(last, p1, p2, flatness)[1:])
                last, last_ctrl = p2, p1
            elif cmd == 'T':
                p1 = (2 * last[0] - last_ctrl[0], 2 * last[1] - last_ctrl[1]) if last_ctrl else last
                p2 = (params[0] / s, params[1] / s)
                current.extend(self._flatten_quadratic_bezier(last, p1, p2, flatness)[1:])
                last, last_ctrl = p2, p1
            elif cmd == 'A':
                rx, ry, rot, large, sweep = params[0] / s, params[1] / s, params[2], params[3], params[4]
                end = (params[5] / s, params[6] / s)
                current.extend(self._flatten_arc(last, rx, ry, rot, large, sweep, end, flatness)[1:])
                last, last_ctrl = end, None
            elif cmd == 'Z':
                if current:
                    current.append(current[0])
                    last = current[0]
                last_ctrl = None

        if current:
            subpaths.append(current)
        return subpaths
