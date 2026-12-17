import { PageHeader, projectsLink, SectionLinks } from "@/components/PageLayout"
import ItemSpecification from "@/ItemSpecification"
import ProjectActivity from "@/ProjectActivity"
import ProjectOffers from "@/ProjectOffers"
import ProjectSourcing from "@/ProjectSourcing"
import { currentPersonaId } from "@/persona"
import { itemSections, projectItemSectionPath, projectItemsPath, type Item, type Workspace } from "@/projectApi"

export default function ProjectItem({ data, item, view, rfqId, itemVendorId, vendorId, refresh }: {
  data: Workspace; item: Item; view: typeof itemSections[number]["id"]; rfqId: number; itemVendorId?: number; vendorId: number
  refresh: () => Promise<void>
}) {
  const projectId = data.project.id
  // The activity log is an audit view: only the operations director sees it.
  const links = itemSections.filter(({ id }) => id !== "activity" || currentPersonaId() === "director").map(({ id, label }) => ({ id, label, href: projectItemSectionPath(projectId, item.id, id) }))

  return (
    <>
      <PageHeader title={item.name} ancestors={[projectsLink, { href: projectItemsPath(projectId), label: data.project.name }]}
        facts={[
          ...(item.closed_at ? [{ label: "Status", value: "Closed · Contract signed" }] : []),
          ...(item.reference ? [{ label: "Reference", value: item.reference }] : []),
          ...(item.quantity ? [{ label: "Quantity", value: item.quantity }] : []),
        ]} />
      <SectionLinks label="Item sections" links={links} active={view} nested={view === "rfqs" && (itemVendorId !== undefined || rfqId > 0)} />
      {view === "spec" && <ItemSpecification data={data} item={item} refresh={refresh} />}
      {view === "rfqs" && <ProjectSourcing data={data} item={item} rfqId={rfqId}
        itemVendorId={itemVendorId} vendorId={vendorId} refresh={refresh} />}
      {view === "quotes" && <ProjectOffers data={data} itemId={item.id} refresh={refresh} />}
      {view === "activity" && <ProjectActivity data={data} itemId={item.id} refresh={refresh} />}
    </>
  )
}
