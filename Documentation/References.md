# References and how to cite

Using a picture, a video or the code in a paper, a talk or a web page? Cite three things: AstroCanvas, the data in the
picture, and the software that did the work. All entries below are also in one BibTeX file:
[astrocanvas.bib](assets/astrocanvas.bib).

## AstroCanvas

There is no AstroCanvas paper yet. Cite the repository, with the version you used:

> AstroCanvas, version 0.2.0. <https://github.com/Stanley-Lee-glitch/AstroCanvas>

Every run writes the version and the commit into `Output/sequence.json` (`versions`,
[Architecture](Architecture.md)).

## Example data

What to cite when you show one of the [examples](Examples.md) or [viewers](Viewers.md):

| Example | Data | Simulation code and physics |
|---|---|---|
| Star Formation | simulation of [Tu et al. 2024](#tu-2024), in [AstroCanvas data](https://drive.google.com/drive/folders/145_3jrLwfQlxYX7l-IIrTqotAg2X08x_?usp=sharing) | Athena++: [Stone et al. 2020](#stone-2020); its self-gravity: [Tomida & Stone 2023](#tomida-2023) |
| Strömgren ionisation front | snapshot from T. K. Chan, [Chan et al. 2026](#chan-2026), in [AstroCanvas data](https://drive.google.com/drive/folders/145_3jrLwfQlxYX7l-IIrTqotAg2X08x_?usp=sharing) | SWIFT: [Schaller et al. 2024](#schaller-2024); SPHENIX hydrodynamics: [Borrow et al. 2022](#borrow-2022); radiation: [Chan et al. 2021](#chan-2021); CHIMES chemistry: [Richings et al. 2014a](#richings-2014a), [2014b](#richings-2014b); the two together (SPARCS): [Chan et al. 2026](#chan-2026) |
| Planet Impact | our run of the giant-impact example that comes with SWIFT, the Moon-forming impact of [Kegerreis et al. 2022](#kegerreis-2022) with fewer particles, in [AstroCanvas data](https://drive.google.com/drive/folders/145_3jrLwfQlxYX7l-IIrTqotAg2X08x_?usp=sharing) | SWIFT: [Schaller et al. 2024](#schaller-2024); planetary SPH: [Kegerreis et al. 2019](#kegerreis-2019); ANEOS materials: [Stewart et al. 2020](#stewart-2020), [2019](#stewart-2019-forsterite), [Stewart 2020a](#stewart-2020-fe85si15) |
| Cosmological structure | yt sample data, [`enzo_tiny_cosmology`](https://yt-project.org/data/enzo_tiny_cosmology.tar.gz) | Enzo: [Bryan et al. 2014](#bryan-2014), [Brummel-Smith et al. 2019](#brummel-smith-2019) |
| Isolated galaxy | yt sample data, [`IsolatedGalaxy`](https://yt-project.org/data/IsolatedGalaxy.tar.gz) | Enzo: [Bryan et al. 2014](#bryan-2014), [Brummel-Smith et al. 2019](#brummel-smith-2019) |
| Two collapsing spheres | yt sample data, [`ActiveParticleTwoSphere`](https://yt-project.org/data/ActiveParticleTwoSphere.tar.gz) | Enzo: [Bryan et al. 2014](#bryan-2014), [Brummel-Smith et al. 2019](#brummel-smith-2019) |
| Sloshing gas in a galaxy cluster | yt sample data, [`GasSloshingLowRes`](https://yt-project.org/data/GasSloshingLowRes.tar.gz) | FLASH: [Fryxell et al. 2000](#fryxell-2000) |
| Sedov blast wave | yt sample data, [`Sedov3D`](https://yt-project.org/data/Sedov3D.tar.gz) | FLASH: [Fryxell et al. 2000](#fryxell-2000) |
| Turbulent gas | yt sample data, [`TurbBoxLowRes`](https://yt-project.org/data/TurbBoxLowRes.tar.gz) | Orion2: [Li et al. 2021](#li-2021) |
| Shock hitting a cloud | yt sample data, [`ShockCloud`](https://yt-project.org/data/ShockCloud.tar.gz) | Athena: [Stone et al. 2008](#stone-2008) |

The seven yt sets are from the [yt project's sample data](https://yt-project.org/data/). The yt project offers them for
trying things out and testing, not as published results, and names no paper for them: name the data set, link that page
and cite [Turk et al. 2011](#turk-2011).

## Software and methods

| Part of AstroCanvas | Cite |
|---|---|
| Reading snapshots | yt: [Turk et al. 2011](#turk-2011) |
| Particles onto a grid (`deposit`) | code adapted from swiftsimio: [Borrow & Borrisov 2020](#borrow-2020); Wendland C2 kernel: [Dehnen & Aly 2012](#dehnen-2012) |
| Surfaces (`isosurface`) | marching cubes: [Lewiner et al. 2003](#lewiner-2003), in scikit-image: [van der Walt et al. 2014](#van-der-walt-2014) |
| Material states of planets (`phase_fields`) | ANEOS tables: [Stewart et al. 2020](#stewart-2020) and the table of each material |
| Automatic camera | shrinking spheres: [Power et al. 2003](#power-2003) |
| `turbo` colours | [Mikhailov 2019](#mikhailov-2019) |
| Volume files (`.vdb`) | OpenVDB: [Museth 2013](#museth-2013) |
| Rendering | Blender, Blender Foundation, <https://www.blender.org>, with the version you used |
| Numerics | NumPy: [Harris et al. 2020](#harris-2020); SciPy: [Virtanen et al. 2020](#virtanen-2020); Numba: [Lam et al. 2015](#lam-2015); Matplotlib: [Hunter 2007](#hunter-2007); h5py: <https://www.h5py.org> |

Your own data: cite the simulation code that made it and the paper of the run, besides the parts above that you used.

## Reference list

### Simulations shown

- <a id="kegerreis-2022"></a>Kegerreis J. A., Ruiz-Bonilla S., Eke V. R., Massey R. J., Sandnes T. D. & Teodoro L. F. A. (2022). Immediate Origin of the Moon as a Post-impact Satellite. *The Astrophysical Journal Letters*, 937(2), L40. [doi:10.3847/2041-8213/ac8d96](https://doi.org/10.3847/2041-8213/ac8d96)
- <a id="tu-2024"></a>Tu Y., Li Z.-Y., Lam K. H., Tomida K. & Hsu C.-Y. (2024). Protostellar discs fed by dense collapsing gravomagneto sheetlets. *Monthly Notices of the Royal Astronomical Society*, 527(4), 10131–10150. [doi:10.1093/mnras/stad3843](https://doi.org/10.1093/mnras/stad3843)

### Simulation codes

- <a id="borrow-2022"></a>Borrow J., Schaller M., Bower R. G. & Schaye J. (2022). Sphenix: smoothed particle hydrodynamics for the next generation of galaxy formation simulations. *Monthly Notices of the Royal Astronomical Society*, 511(2), 2367–2389. [doi:10.1093/mnras/stab3166](https://doi.org/10.1093/mnras/stab3166)
- <a id="brummel-smith-2019"></a>Brummel-Smith C., Bryan G., Butsky I., et al. (2019). ENZO: An Adaptive Mesh Refinement Code for Astrophysics (Version 2.6). *Journal of Open Source Software*, 4(42), 1636. [doi:10.21105/joss.01636](https://doi.org/10.21105/joss.01636)
- <a id="bryan-2014"></a>Bryan G. L., Norman M. L., O'Shea B. W., et al. (2014). ENZO: An Adaptive Mesh Refinement Code for Astrophysics. *The Astrophysical Journal Supplement Series*, 211(2), 19. [doi:10.1088/0067-0049/211/2/19](https://doi.org/10.1088/0067-0049/211/2/19)
- <a id="chan-2021"></a>Chan T. K., Theuns T., Bower R. & Frenk C. (2021). Smoothed particle radiation hydrodynamics: two-moment method with local Eddington tensor closure. *Monthly Notices of the Royal Astronomical Society*, 505(4), 5784–5814. [doi:10.1093/mnras/stab1686](https://doi.org/10.1093/mnras/stab1686)
- <a id="chan-2026"></a>Chan T. K., Richings A. J., Theuns T., Liu Y., Schaller M. & Ivkovic M. (2026). Sparcs – combining radiation hydrodynamics with non-equilibrium metal chemistry in the Swift astrophysical code. *Monthly Notices of the Royal Astronomical Society*, 546(2), stag004. [doi:10.1093/mnras/stag004](https://doi.org/10.1093/mnras/stag004)
- <a id="fryxell-2000"></a>Fryxell B., Olson K., Ricker P., et al. (2000). FLASH: An Adaptive Mesh Hydrodynamics Code for Modeling Astrophysical Thermonuclear Flashes. *The Astrophysical Journal Supplement Series*, 131(1), 273–334. [doi:10.1086/317361](https://doi.org/10.1086/317361)
- <a id="kegerreis-2019"></a>Kegerreis J. A., Eke V. R., Gonnet P. G., Korycansky D. G., Massey R. J., Schaller M. & Teodoro L. F. A. (2019). Planetary giant impacts: convergence of high-resolution simulations using efficient spherical initial conditions and Swift. *Monthly Notices of the Royal Astronomical Society*, 487(4), 5029–5040. [doi:10.1093/mnras/stz1606](https://doi.org/10.1093/mnras/stz1606)
- <a id="li-2021"></a>Li P., Cunningham A., Gaches B., et al. (2021). ORION2: A magnetohydrodynamics code for star formation. *Journal of Open Source Software*, 6(68), 3771. [doi:10.21105/joss.03771](https://doi.org/10.21105/joss.03771)
- <a id="richings-2014a"></a>Richings A. J., Schaye J. & Oppenheimer B. D. (2014a). Non-equilibrium chemistry and cooling in the diffuse interstellar medium – I. Optically thin regime. *Monthly Notices of the Royal Astronomical Society*, 440, 3349. [doi:10.1093/mnras/stu525](https://doi.org/10.1093/mnras/stu525)
- <a id="richings-2014b"></a>Richings A. J., Schaye J. & Oppenheimer B. D. (2014b). Non-equilibrium chemistry and cooling in the diffuse interstellar medium – II. Shielded gas. *Monthly Notices of the Royal Astronomical Society*, 442, 2780. [doi:10.1093/mnras/stu1046](https://doi.org/10.1093/mnras/stu1046)
- <a id="schaller-2024"></a>Schaller M., Borrow J., Draper P. W., et al. (2024). Swift: a modern highly parallel gravity and smoothed particle hydrodynamics solver for astrophysical and cosmological applications. *Monthly Notices of the Royal Astronomical Society*, 530(2), 2378–2419. [doi:10.1093/mnras/stae922](https://doi.org/10.1093/mnras/stae922)
- <a id="stone-2008"></a>Stone J. M., Gardiner T. A., Teuben P., Hawley J. F. & Simon J. B. (2008). Athena: A New Code for Astrophysical MHD. *The Astrophysical Journal Supplement Series*, 178(1), 137–177. [doi:10.1086/588755](https://doi.org/10.1086/588755)
- <a id="stone-2020"></a>Stone J. M., Tomida K., White C. J. & Felker K. G. (2020). The Athena++ Adaptive Mesh Refinement Framework: Design and Magnetohydrodynamic Solvers. *The Astrophysical Journal Supplement Series*, 249(1), 4. [doi:10.3847/1538-4365/ab929b](https://doi.org/10.3847/1538-4365/ab929b)
- <a id="tomida-2023"></a>Tomida K. & Stone J. M. (2023). The Athena++ Adaptive Mesh Refinement Framework: Multigrid Solvers for Self-gravity. *The Astrophysical Journal Supplement Series*, 266(1), 7. [doi:10.3847/1538-4365/acc2c0](https://doi.org/10.3847/1538-4365/acc2c0)

### Material tables

- <a id="stewart-2019-forsterite"></a>Stewart S. T., Davies E. J., Duncan M. S., Lock S. J., Root S., Townsend J. P., Kraus R. G., Caracas R. & Jacobsen S. B. (2019). Equation of State Model Forsterite-ANEOS-SLVTv1.0G1: Documentation and Comparisons. *Zenodo*. [doi:10.5281/zenodo.3478631](https://doi.org/10.5281/zenodo.3478631)
- <a id="stewart-2020"></a>Stewart S. T., Davies E. J., Duncan M. S., Lock S. J., Root S., Townsend J. P., Kraus R. G., Caracas R. & Jacobsen S. B. (2020). The shock physics of giant impacts: Key requirements for the equations of state. *AIP Conference Proceedings*, 2272, 080003. [doi:10.1063/12.0000946](https://doi.org/10.1063/12.0000946)
- <a id="stewart-2020-fe85si15"></a>Stewart S. T. (2020a). Equation of State Model Fe85Si15-ANEOS: Development and documentation (Version SLVTv0.2G1). *Zenodo*. [doi:10.5281/zenodo.3866550](https://doi.org/10.5281/zenodo.3866550)
- <a id="stewart-2020-iron"></a>Stewart S. T. (2020b). Equation of State Model Iron ANEOS: Documentation and Comparisons (Version SLVTv0.2G1). *Zenodo*. [doi:10.5281/zenodo.3866507](https://doi.org/10.5281/zenodo.3866507)

### Methods

- <a id="borrow-2020"></a>Borrow J. & Borrisov A. (2020). swiftsimio: A Python library for reading SWIFT data. *Journal of Open Source Software*, 5(52), 2430. [doi:10.21105/joss.02430](https://doi.org/10.21105/joss.02430)
- <a id="dehnen-2012"></a>Dehnen W. & Aly H. (2012). Improving convergence in smoothed particle hydrodynamics simulations without pairing instability. *Monthly Notices of the Royal Astronomical Society*, 425(2), 1068–1082. [doi:10.1111/j.1365-2966.2012.21439.x](https://doi.org/10.1111/j.1365-2966.2012.21439.x)
- <a id="lewiner-2003"></a>Lewiner T., Lopes H., Vieira A. W. & Tavares G. (2003). Efficient Implementation of Marching Cubes' Cases with Topological Guarantees. *Journal of Graphics Tools*, 8(2), 1–15. [doi:10.1080/10867651.2003.10487582](https://doi.org/10.1080/10867651.2003.10487582)
- <a id="mikhailov-2019"></a>Mikhailov A. (2019). Turbo, An Improved Rainbow Colormap for Visualization. *Google Research Blog*. [research.google](https://research.google/blog/turbo-an-improved-rainbow-colormap-for-visualization/)
- <a id="power-2003"></a>Power C., Navarro J. F., Jenkins A., et al. (2003). The inner structure of ΛCDM haloes – I. A numerical convergence study. *Monthly Notices of the Royal Astronomical Society*, 338, 14–34. [doi:10.1046/j.1365-8711.2003.05925.x](https://doi.org/10.1046/j.1365-8711.2003.05925.x)

### Software

- <a id="harris-2020"></a>Harris C. R., Millman K. J., van der Walt S. J., et al. (2020). Array programming with NumPy. *Nature*, 585(7825), 357–362. [doi:10.1038/s41586-020-2649-2](https://doi.org/10.1038/s41586-020-2649-2)
- <a id="hunter-2007"></a>Hunter J. D. (2007). Matplotlib: A 2D Graphics Environment. *Computing in Science & Engineering*, 9(3), 90–95. [doi:10.1109/MCSE.2007.55](https://doi.org/10.1109/MCSE.2007.55)
- <a id="lam-2015"></a>Lam S. K., Pitrou A. & Seibert S. (2015). Numba: a LLVM-based Python JIT compiler. *Proceedings of the Second Workshop on the LLVM Compiler Infrastructure in HPC*, 1–6. [doi:10.1145/2833157.2833162](https://doi.org/10.1145/2833157.2833162)
- <a id="museth-2013"></a>Museth K. (2013). VDB: High-resolution sparse volumes with dynamic topology. *ACM Transactions on Graphics*, 32(3), 1–22. [doi:10.1145/2487228.2487235](https://doi.org/10.1145/2487228.2487235)
- <a id="turk-2011"></a>Turk M. J., Smith B. D., Oishi J. S., et al. (2011). yt: A Multi-code Analysis Toolkit for Astrophysical Simulation Data. *The Astrophysical Journal Supplement Series*, 192(1), 9. [doi:10.1088/0067-0049/192/1/9](https://doi.org/10.1088/0067-0049/192/1/9)
- <a id="van-der-walt-2014"></a>van der Walt S., Schönberger J. L., Nunez-Iglesias J., et al. (2014). scikit-image: image processing in Python. *PeerJ*, 2, e453. [doi:10.7717/peerj.453](https://doi.org/10.7717/peerj.453)
- <a id="virtanen-2020"></a>Virtanen P., Gommers R., Oliphant T. E., et al. (2020). SciPy 1.0: fundamental algorithms for scientific computing in Python. *Nature Methods*, 17(3), 261–272. [doi:10.1038/s41592-019-0686-2](https://doi.org/10.1038/s41592-019-0686-2)

### Similar tools

- <a id="marin-2025"></a>Marín J., Baptiste T. M. G., Rodero C., Williams S. E., Niederer S. A. & García-Fernández I. (2025). SciBlend: Advanced data visualization workflows within Blender. *Computers & Graphics*, 130, 104264. [doi:10.1016/j.cag.2025.104264](https://doi.org/10.1016/j.cag.2025.104264)
- <a id="naiman-2016"></a>Naiman J. P. (2016). AstroBlend: An astrophysical visualization package for Blender. *Astronomy and Computing*, 15, 50–60. [doi:10.1016/j.ascom.2016.02.002](https://doi.org/10.1016/j.ascom.2016.02.002)
- <a id="naiman-2017"></a>Naiman J. P., Borkiewicz K. & Christensen A. J. (2017). Houdini for Astrophysical Visualization. *Publications of the Astronomical Society of the Pacific*, 129(975), 058008. [doi:10.1088/1538-3873/aa51b3](https://doi.org/10.1088/1538-3873/aa51b3)
