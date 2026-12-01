cpoly — Controls the number and tuning of polyphonic voices
===========================================================

Initline
---------

.. code::
    
    cpoly(name='poly', label='Polyphony', min=1, max=10, init=1, help='')
    
Description
------------

cpoly is a widget conceived to help manage the voice polyphony of a 
module. cpoly comes with a popup menu that allows the user to choose how 
many instances (voices) of a process will be simultaneously playing. It 
also provides another popup to choose the type of polyphony (phasing, 
chorus, out-of-tune or one of the provided chords).

Choose **18 - Hasegawa** under **Polyphony Chords** to tune the voices
as partials of a shared virtual fundamental. The base voice keeps its pitch
and represents the **Series Anchor**. Each additional voice is transposed
by its harmonic rank divided by the anchor rank. For example, an anchor of
13 and a rank of 17 give the ratio 17/13.

**Low Harmonic** and **High Harmonic** set the inclusive range for rank
draws from 1 to 34. With a **Random** anchor the base rank comes from the
same range. A fixed anchor can sit outside it. The draw uses distinct
non-anchor ranks before repeating them when the range is narrow. **Variation**
selects a repeatable draw. The settings apply when playback or rendering
starts, and the resulting voicing is held for that performance.

The mode adapts the rank selection in the `Hasegawa harmonizer
<https://github.com/edumeneses/Hasegawa>`_ and Robert Hasegawa's work on
`tone representation
<https://hasegawa.research.mcgill.ca/pdf/Hasegawa-Tone_Representation_2006.pdf>`_.

cpoly has two values that are passed to the processing module: the number 
of voices and the voice spread. The number of voices can be collected 
using `self.number_of_voices`. `self.polyphony_spread` gives access to 
the transposition factors defined by the type of polyphony.

If a csampler is used, you don't need to take care of polyphony, it's 
automatically handled inside the csampler. Without a csampler, user can 
retrieve polyphony popups values with these builtin reserved 
variables :
    
    **self.number_of_voices**: int
        Number of layers of polyphony
    **self.polyphony_spread**: list of floats
        Transposition factors as a list of floats
    **self.polyphony_scaling**: float
        An amplitude factor based on the number of voices

Notes 
-------

The cpoly interface object and its associated variables can be used in 
the dsp module any way one sees fit.

No more than one `cpoly` can be declared in a module.

Parameters
-----------

    **name**: str
        Name of the widget.
    **label**: str
        Label shown in the interface.
    **min**: int
        Minimum value for the number of layers slider.
    **max**: int
        Maximum value for the number of layers slider.
    **init**: int
        Initial value for the number of layers slider.
    **help**: str
        Help string shown in the cpoly tooltip.
