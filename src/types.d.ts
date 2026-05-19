declare module "*.png" {
    const content: any;
    export default content;
}

declare module "prettier";

declare module "prettier/parser-babel";

declare module "vm-browserify";

declare module "web-vitals" {
    export interface Metric {
        name: string;
        value: number;
        id: string;
        delta: number;
        rating: "good" | "needs-improvement" | "poor";
        entries?: PerformanceEntry[];
    }

    export function onCLS(callback: (metric: Metric) => void): void;
    export function onFID(callback: (metric: Metric) => void): void;
    export function onLCP(callback: (metric: Metric) => void): void;
}

declare module "xlsx";

interface ImportMetaEnv {
    readonly MODE: string;
    // 允许访问其他自定义环境变量
    readonly [key: string]: any;
}

interface ImportMeta {
    readonly env: ImportMetaEnv;
}
