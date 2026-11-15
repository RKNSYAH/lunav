
KPL/MK
   meta-kernel to calculate the position of the Moon relative to an observer on Earth
      Version 1.0.0 07-NOV-2026
   The names and contents of the kernels referenced by this
   meta-kernel are as follows:
   File Name                       Description
   ------------------------------  ------------------------------
   de440s.bsp                      Planetary ephemeris SPK,
                                   subsetted to cover only
                                   time range of interest.

   moon_pa_de440_200625.bpc        Moon orientation data, 
                                   based on DE440.

   moon_de440_250416.tf            Moon reference frame data, 
                                   based on DE440.

   pck00011.tpc                    Orientation data for planets, 
                                   natural satellites, the Sun, 
                                   and selected asteroids
\begindata
   KERNELS_TO_LOAD = (
           'kernel/spk/de440s.bsp'
           'kernel/pck/moon_pa_de440_200625.bpc'
           'kernel/fk/moon_de440_250416.tf'
           'kernel/pck/pck00011.tpc
                     )
\begintext
