import { PageHeader, projectsLink, SectionLinks } from "@/components/PageLayout"
import ItemSpecification from "@/ItemSpecification"
import ProjectActivity from "@/ProjectActivity"
import ProjectOffers from "@/ProjectOffers"
import ProjectSourcing from "@/ProjectSourcing"
import { itemSections, projectItemSectionPath, projectItemsPath, type Item, type Workspace } from "@/projectApi"

export default function ProjectItem({ data, item, view, rfqId, itemVendorId, vendorId, refresh }: {
  data: Workspace; item: Item; view: typeof itemSections[number]["id"]; rfqId: number; itemVendorId?: number; vendorId: number
  refresh: () => Promise<void>
}) {
  const projectId = data.project.id
  const links = itemSections.map(({ id, label }) => ({ id, label, href: projectItemSectionPath(projectId, item.id, id) }))

  return (
    <>
      <PageHeader title={item.name} ancestors={[projectsLink, { href: projectItemsPath(projectId), label: data.project.name }]}
        description={(item.reference || item.quantity) && <div className="flex flex-wrap gap-x-4 gap-y-1 wrap-anywhere">
          {item.reference && <span>Reference <strong className="font-medium text-foreground">{item.reference}</strong></span>}
          {item.quantity && <span>Quantity <strong className="font-medium text-foreground">{item.quantity}</strong></span>}
        </div>} />
      <SectionLinks label="Item sections" links={links} active={view} nested={view === "rfqs" && (itemVendorId !== undefined || rfqId > 0)} />
      {view === "spec" && <ItemSpecification data={data} item={item} refresh={refresh} />}
      {view === "rfqs" && <ProjectSourcing data={data} item={item} rfqId={rfqId}
        itemVendorId={itemVendorId} vendorId={vendorId} refresh={refresh} />}
      {view === "quotes" && <ProjectOffers data={data} itemId={item.id} refresh={refresh} />}
      {view === "activity" && <ProjectActivity data={data} itemId={item.id} refresh={refresh} />}
    </>
  )
}
