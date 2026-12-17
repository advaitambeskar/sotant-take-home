import { createColumnHelper, metaHelper, tableFeatures, useTable, type ColumnDef, type RowData } from "@tanstack/react-table"
import { cn } from "@/lib/utils"

const features = tableFeatures({
  columnMeta: metaHelper<{ rowHeader?: boolean; headerClassName?: string; cellClassName?: string }>(),
})

export function dataColumns<T extends RowData>() {
  return createColumnHelper<typeof features, T>()
}

export default function DataTable<T extends RowData>({ label, rows, columns, rowId, rowClassName }: {
  label: string
  rows: T[]
  columns: ColumnDef<typeof features, T>[]
  rowId: (row: T) => string
  rowClassName?: (row: T) => string | undefined
}) {
  const table = useTable({ features, data: rows, columns, getRowId: rowId })
  return (
    <div className="surface overflow-x-auto">
      <table aria-label={label} className="w-full text-left text-sm">
        <thead className="glass-subtle border-b border-border text-xs tracking-[0.04em] text-muted-foreground uppercase">
          {table.getHeaderGroups().map((group) => (
            <tr key={group.id}>
              {group.headers.map((header) => (
                <th key={header.id} scope="col"
                  className={cn("px-4 py-3 font-semibold", header.column.columnDef.meta?.headerClassName)}>
                  {header.isPlaceholder ? null : <table.FlexRender header={header} />}
                </th>
              ))}
            </tr>
          ))}
        </thead>
        <tbody className="divide-y divide-border">
          {table.getRowModel().rows.map((row) => (
            <tr key={row.id} className={cn("data-row align-top transition-[background-color] duration-100 hover:bg-glass-hover", rowClassName?.(row.original))}>
              {row.getAllCells().map((cell) => {
                const { rowHeader, cellClassName } = cell.column.columnDef.meta ?? {}
                const Cell = rowHeader ? "th" : "td"
                return (
                  <Cell key={cell.id} scope={rowHeader ? "row" : undefined}
                    className={cn("px-4 py-3 wrap-anywhere", rowHeader && "font-semibold", cellClassName)}>
                    <table.FlexRender cell={cell} />
                  </Cell>
                )
              })}
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  )
}
