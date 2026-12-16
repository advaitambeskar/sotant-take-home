import { createColumnHelper, metaHelper, tableFeatures, useTable, type ColumnDef, type RowData } from "@tanstack/react-table"
import { cn } from "@/lib/utils"

const features = tableFeatures({
  columnMeta: metaHelper<{ rowHeader?: boolean; cellClassName?: string }>(),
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
        <thead className="border-b border-border bg-secondary text-muted-foreground">
          {table.getHeaderGroups().map((group) => (
            <tr key={group.id}>
              {group.headers.map((header) => (
                <th key={header.id} scope="col" className="px-4 py-3 font-medium">
                  {header.isPlaceholder ? null : <table.FlexRender header={header} />}
                </th>
              ))}
            </tr>
          ))}
        </thead>
        <tbody className="divide-y divide-border">
          {table.getRowModel().rows.map((row) => (
            <tr key={row.id} className={cn("align-top", rowClassName?.(row.original))}>
              {row.getAllCells().map((cell) => {
                const { rowHeader, cellClassName } = cell.column.columnDef.meta ?? {}
                const Cell = rowHeader ? "th" : "td"
                return (
                  <Cell key={cell.id} scope={rowHeader ? "row" : undefined}
                    className={cn("px-4 py-3 wrap-anywhere", rowHeader && "font-medium", cellClassName)}>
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
