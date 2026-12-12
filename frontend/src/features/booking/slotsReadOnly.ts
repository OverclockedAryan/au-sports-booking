import { createContext } from 'react';

/** True for students who aren't approved: the grid is shown but no time can be picked. */
export const SlotsReadOnlyContext = createContext(false);
