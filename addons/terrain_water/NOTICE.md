# Third-party material

- **Delaunator** (MIT, © Patryk Grech), [delaunator-sharp](https://github.com/nol1fe/delaunator-sharp)
  1.0.11 at commit `d259dae`, copied into `core/delaunator` with its licence.
  Changed only in namespace and nullable setting.
- **SciPy** (BSD-3-Clause, © the SciPy developers): `CloughTocher.cs` follows the
  method and formulas of `CloughTocher2DInterpolator`.
- **meanderpy** (Apache-2.0, © Zoltán Sylvester): `Bends.cs` ports its curvature,
  migration-rate, cutoff and resampling steps, adapted to C# and to banks of
  varying height. <https://github.com/zsylvester/meanderpy>
