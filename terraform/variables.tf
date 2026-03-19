variable "aws_region"    { default = "us-east-1" }
variable "cluster_name"  { default = "eks-demo" }
variable "kubernetes_version" { default = "1.29" }
variable "vpc_cidr"      { default = "10.0.0.0/16" }
variable "node_instance_type" { default = "t3.medium" }
variable "node_desired"  { default = 2; type = number }
variable "node_min"      { default = 1; type = number }
variable "node_max"      { default = 6; type = number }
variable "use_spot"      { default = true;  type = bool; description = "Use Spot instances for app nodes (cost saving)" }
variable "cluster_public_access_cidrs" {
  default = ["0.0.0.0/0"]
  type    = list(string)
  description = "CIDRs allowed to access the cluster API (restrict in prod)"
}
variable "common_tags" {
  default = { Project = "k8s-orchestration", ManagedBy = "terraform", Environment = "demo" }
}
