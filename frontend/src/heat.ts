import type { ExpressionSpecification } from 'maplibre-gl'
import { LEVELS, NO_DATA_COLOR } from './risk'

// The heatmap colour comes from feature-state, so moving the slider only updates GPU paint
// buffers. Changing a data-driven paint expression instead would re-tile the source each tick.
export const HEAT_LEVEL: ExpressionSpecification = ['coalesce', ['feature-state', 'level'], -1]
export const HEAT_COLOR = ['match', HEAT_LEVEL, ...LEVELS.flatMap((l) => [l.level, l.color]), NO_DATA_COLOR] as unknown as ExpressionSpecification
// No-data cells stay visible (grey), so failed weather never looks clearer than calm weather.
export const HEAT_OPACITY: ExpressionSpecification = ['match', HEAT_LEVEL, 0, 0.1, 1, 0.4, 2, 0.5, 3, 0.6, 4, 0.65, 0.35]
