import type { NextRequest } from "next/server";
import { proxy } from "./proxy";
async function handle(request: NextRequest) { return proxy(request, ""); }
export const GET = handle;
export const POST = handle;
export const PUT = handle;
export const DELETE = handle;
