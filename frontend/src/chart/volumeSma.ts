import { registerNativeIndicator } from '@luxalgo/vela/plugin';
import { classicDescriptor, num, str } from '../../vendor/vela/src/core/native-indicators/classics/define';
import { colorInput, lengthInput } from '../../vendor/vela/src/core/native-indicators/classics/shared';
import { sma, volumes } from '../../vendor/vela/src/core/native-indicators/classics/math';

/** Volume with its moving average in one pane. Vela has the two only as separate studies. */
registerNativeIndicator(
    classicDescriptor({
        type: 'ml-volume-sma',
        title: 'Volume SMA',
        shortTitle: 'Vol SMA',
        overlay: false,
        inputs: [lengthInput(20), colorInput('#d28e05', 'Average'), colorInput('#787b86', 'Volume', 'volumeColor')],
        compute: (bars, inputs) => {
            const v = volumes(bars);
            return {
                plots: [
                    { key: 'volume', title: 'Volume', kind: 'histogram', base: 0, values: v, color: `${str(inputs, 'volumeColor', '#787b86').slice(0, 7)}80` },
                    { key: 'sma', title: 'Average', values: sma(v, num(inputs, 'length', 20)), color: str(inputs, 'color', '#d28e05') },
                ],
            };
        },
    }),
);
